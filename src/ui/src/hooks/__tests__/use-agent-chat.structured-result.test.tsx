// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A table, chart or text result in Agent Chat's final reply, found the way the server
 * finds it.
 *
 * The hook used to take the first `"responseType"` in the reply and count braces from
 * the `{` before it without skipping string values, so a `{` or `}` inside a header,
 * a cell or a chart label ended the object early: `JSON.parse` failed and the table
 * or chart was shown as raw text, or an earlier draft object was rendered instead of
 * the answer. These tests drive the real hook and context with the stream mocked, and
 * read the message the chat renders.
 *
 * The server searches a reply for the result object only when it comes from an agent told
 * to reply in the result format, and says on the final message and the stored reply
 * whether such an agent returned a result in the turn (`resultFormat`). A reply it marks
 * false is text whatever it quotes, so a Code Intelligence answer quoting the format's
 * example table is not shown as that table; a stored reply without the mark is searched.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';

import useAgentChat from '../use-agent-chat';
import { AgentChatProvider, useAgentChatContext } from '../../contexts/agentChat';
import { renderHookWithIntl } from '../../test-utils/renderWithIntl';
import type { ChatMessage } from '../../types/agent-chat';

const { streamChat, graphql } = vi.hoisted(() => ({ streamChat: vi.fn(), graphql: vi.fn() }));

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../api/stream-client', () => ({ streamChat }));
vi.mock('../../api/chat-poll', () => ({ fetchAssistantKeys: vi.fn(), pollForAssistantReply: vi.fn() }));
vi.mock('../../aws-exports', () => ({ streamUrl: 'https://stream.example/' }));
vi.mock('../use-current-session-creds', () => ({
  default: () => ({ currentCredentials: { accessKeyId: 'ASIASCOPEDKEYEXAMPLE', secretAccessKey: 'x' } }),
}));
vi.mock('../../graphql/generated', () => ({
  sendAgentChatMessage: 'sendAgentChatMessage',
  onAgentChatMessageUpdate: 'onAgentChatMessageUpdate',
  getChatMessages: 'getChatMessages',
}));

type OnEvent = (event: Partial<ChatMessage>) => void;

const stream: { onEvent: OnEvent | null; end: () => void } = { onEvent: null, end: () => undefined };

const renderChat = () =>
  renderHookWithIntl(() => ({ chat: useAgentChat(), ctx: useAgentChatContext() }), {
    locale: 'en',
    enabledLocales: ['en'],
    wrapper: AgentChatProvider,
  });

/**
 * Sends a question, answers it with `reply` and the server's `resultFormat` mark (an
 * Analytics result unless given), and returns the final assistant message.
 */
const finalMessageFor = async (reply: string, resultFormat: boolean | undefined = true): Promise<ChatMessage> => {
  const view = renderChat();
  const sid = view.result.current.ctx.agentChatState.sessionId;
  let sending: Promise<unknown> = Promise.resolve();
  act(() => {
    sending = view.result.current.chat.sendMessage('show me the table');
  });
  await waitFor(() => expect(stream.onEvent).not.toBeNull());
  act(() =>
    stream.onEvent?.({
      sessionId: sid,
      role: 'assistant',
      content: reply,
      messageType: 'assistant_final_response',
      isProcessing: false,
      timestamp: 200,
      resultFormat,
    }),
  );
  await act(async () => {
    stream.end();
    await sending;
  });
  const assistant = view.result.current.ctx.agentChatState.messages.filter((m) => m.role === 'assistant');
  expect(assistant).toHaveLength(1);
  return assistant[0];
};

const TABLE = {
  responseType: 'table',
  headers: [{ id: 'template', label: 'Template {name}', sortable: true }],
  rows: [
    { id: 'row-0', data: { template: 'Dear {customer},' } },
    { id: 'row-1', data: { template: 'closing } brace and "quoted }"' } },
  ],
};

const PLOT = {
  responseType: 'plotData',
  data: { datasets: [{ data: [3, 5], label: 'Count of {status}' }], labels: ['COMPLETED }}', 'FAILED'] },
  options: { responsive: true },
  type: 'bar',
};

/** Loads a stored session holding `reply`, and returns the assistant message it shows. */
const storedMessageFor = async (reply: string, resultFormat: boolean | undefined): Promise<ChatMessage> => {
  graphql.mockResolvedValue({
    data: {
      getChatMessages: [
        { role: 'user', content: 'show me the table', timestamp: '1', isProcessing: false, sessionId: 's-1' },
        { role: 'assistant', content: reply, timestamp: '2', isProcessing: false, sessionId: 's-1', resultFormat },
      ],
    },
  });
  const view = renderChat();
  await act(async () => {
    await view.result.current.chat.loadChatSession('s-1');
  });
  const assistant = view.result.current.ctx.agentChatState.messages.filter((m) => m.role === 'assistant');
  expect(assistant).toHaveLength(1);
  return assistant[0];
};

// A Code Intelligence answer explaining the Analytics agent, quoting the result format's
// example table in a fence the way the orchestrator's prompt writes it.
const EXAMPLE_TABLE = {
  responseType: 'table',
  headers: [{ id: 'col1', label: 'Column 1', sortable: true }],
  rows: [{ id: 'row1', data: { col1: 'value1' } }],
};
const CODE_INTELLIGENCE_REPLY = `The Analytics agent answers with a table like this:\n\n\`\`\`json\n${JSON.stringify(
  EXAMPLE_TABLE,
  null,
  2,
)}\n\`\`\`\n\nThe chat renders \`headers\` as the columns.`;

beforeEach(() => {
  graphql.mockReset();
  streamChat.mockReset();
  streamChat.mockImplementation(
    ({ onEvent }: { onEvent: OnEvent }) =>
      new Promise<void>((resolve) => {
        stream.onEvent = onEvent;
        stream.end = resolve;
      }),
  );
});

afterEach(() => {
  stream.end();
  stream.onEvent = null;
  cleanup();
  window.localStorage.clear();
  I18n.setLanguage('en');
});

describe('the result in the final reply', () => {
  it('is a table when a string in it holds braces', async () => {
    const message = await finalMessageFor(`Here is the table:\n\n\`\`\`json\n${JSON.stringify(TABLE, null, 2)}\n\`\`\``);
    expect(message.parsedData).toMatchObject({ responseType: 'table', data: TABLE, textContent: 'Here is the table:' });
  });

  it('is a chart when its labels hold braces', async () => {
    const message = await finalMessageFor(JSON.stringify(PLOT));
    expect(message.parsedData?.responseType).toBe('plotData');
    expect(message.parsedData?.data).toMatchObject({ data: PLOT.data, options: PLOT.options, type: 'bar' });
  });

  it('is the last valid object, not an earlier draft', async () => {
    const draft = JSON.stringify({ responseType: 'text', content: 'draft' });
    const message = await finalMessageFor(`First attempt: ${draft}\n\nFinal: ${JSON.stringify(TABLE)}`);
    expect(message.parsedData).toMatchObject({ responseType: 'table', data: TABLE });
  });

  it('shows a text result as its content', async () => {
    const message = await finalMessageFor(JSON.stringify({ responseType: 'text', content: 'Use {name}; a lone } is fine.' }));
    expect(message.parsedData).toMatchObject({ responseType: 'text', textContent: 'Use {name}; a lone } is fine.' });
    expect(message.content).toBe('Use {name}; a lone } is fine.');
  });

  it('leaves a prose reply quoting a log event as text', async () => {
    const reply = 'The Lambda logged `{"level": "ERROR", "message": "TaskTimedOut"}` three times.';
    const message = await finalMessageFor(reply);
    expect(message.parsedData).toBeUndefined();
    expect(message.content).toBe(reply);
  });
});

describe('a reply the server marks as holding no result-format result', () => {
  it('is text when it quotes the format example table (streamed)', async () => {
    const message = await finalMessageFor(CODE_INTELLIGENCE_REPLY, false);
    expect(message.parsedData).toBeUndefined();
    expect(message.content).toBe(CODE_INTELLIGENCE_REPLY);
  });

  it('is text when it quotes the format example table (stored)', async () => {
    const message = await storedMessageFor(CODE_INTELLIGENCE_REPLY, false);
    expect(message.parsedData).toBeUndefined();
    expect(message.content).toBe(CODE_INTELLIGENCE_REPLY);
  });
});

describe('a reply the server marks as holding an Analytics result', () => {
  it('is a table (streamed)', async () => {
    const message = await finalMessageFor(JSON.stringify(TABLE), true);
    expect(message.parsedData).toMatchObject({ responseType: 'table', data: TABLE });
  });

  it('is a table (stored)', async () => {
    const message = await storedMessageFor(JSON.stringify(TABLE), true);
    expect(message.parsedData).toMatchObject({ responseType: 'table', data: TABLE });
  });
});

describe('a stored reply from before the server marked replies', () => {
  it('is still searched for its result', async () => {
    const message = await storedMessageFor(JSON.stringify(TABLE), undefined);
    expect(message.parsedData).toMatchObject({ responseType: 'table', data: TABLE });
  });
});
