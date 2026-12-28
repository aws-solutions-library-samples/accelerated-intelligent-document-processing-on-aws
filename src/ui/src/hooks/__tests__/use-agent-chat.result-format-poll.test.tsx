// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The server's `resultFormat` mark on the polling path, where there is no Function URL
 * (AWS GovCloud): the reply arrives from `getChatMessages`, and the chat searches it for a
 * table or chart only when the server marked it as holding a result from an agent told to
 * reply in the result format. The streamed and stored replies are covered in
 * `use-agent-chat.structured-result.test.tsx`.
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

const TABLE = {
  responseType: 'table',
  headers: [{ id: 'col1', label: 'Column 1', sortable: true }],
  rows: [{ id: 'row1', data: { col1: 'value1' } }],
};
const QUOTING_REPLY = `The Analytics agent answers with a table like this:\n\n\`\`\`json\n${JSON.stringify(TABLE)}\n\`\`\``;

const assistantReplyFor = async (content: string, resultFormat: boolean) => {
  poll.mockResolvedValue({ content, timestamp: '2', resultFormat });
  graphql.mockResolvedValue({ data: { sendAgentChatMessage: {} } });
  const { default: useAgentChat } = await import('../use-agent-chat');
  const { AgentChatProvider, useAgentChatContext } = await import('../../contexts/agentChat');
  const { IntlProvider } = await import('react-intl');
  const wrapper = ({ children }: { children: React.ReactNode }): React.JSX.Element => (
    <IntlProvider locale="en" defaultLocale="en" messages={{}} onError={() => undefined}>
      <AgentChatProvider>{children}</AgentChatProvider>
    </IntlProvider>
  );
  const { result } = renderHook(() => ({ chat: useAgentChat(), ctx: useAgentChatContext() }), { wrapper });
  await act(async () => {
    await result.current.chat.sendMessage('show me the table');
  });
  const assistant = result.current.ctx.agentChatState.messages.filter((m) => m.role === 'assistant');
  expect(assistant).toHaveLength(1);
  return assistant[0];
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

describe('a polled reply', () => {
  it('is text when the server marks it as holding no result-format result', async () => {
    const message = await assistantReplyFor(QUOTING_REPLY, false);
    expect(message.parsedData).toBeUndefined();
    expect(message.content).toBe(QUOTING_REPLY);
  });

  it('is a table when the server marks it as holding an Analytics result', async () => {
    const message = await assistantReplyFor(JSON.stringify(TABLE), true);
    expect(message.parsedData).toMatchObject({ responseType: 'table', data: TABLE });
  });
});
