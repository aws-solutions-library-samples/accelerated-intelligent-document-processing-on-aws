// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The chat panel on the streaming path when the document's profile sends chat to its Lambda
 * function (`chat.model: LambdaHook`): the panel shows the function in place of the model
 * picker, names no model in the request (the server ignores one), and shows the reply the
 * function returns in one piece, with no streamed deltas before it. On a profile with a
 * Bedrock chat model the picker stays, without the LambdaHook entry the schema lists.
 */
import React from 'react';
import { act, fireEvent, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { StreamChatOptions } from '../../../api/stream-client';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  streamChat: vi.fn<(options: StreamChatOptions) => Promise<void>>(),
  config: {
    schema: { properties: { chat: { properties: { model: { enum: ['LambdaHook', 'model-a', 'model-b'] } } } } },
    mergedConfig: { chat: { model: 'LambdaHook' } } as Record<string, unknown>,
  },
  creds: { currentCredentials: { accessKeyId: 'AKIDEXAMPLE', secretAccessKey: 'secret', sessionToken: 'token' } },
}));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: state.graphql }) }));
vi.mock('../../../hooks/use-configuration', () => ({ default: () => state.config }));
vi.mock('../../../hooks/use-current-session-creds', () => ({ default: () => state.creds }));
vi.mock('../../../aws-exports', () => ({ default: {}, apiBaseUrl: '', streamUrl: 'https://stream.example.com/', awsRegion: 'us-east-1' }));
vi.mock('../../../api/stream-client', () => ({ streamChat: state.streamChat }));
vi.mock('../../../api/chat-poll', () => ({ fetchAssistantKeys: vi.fn(), pollForAssistantReply: vi.fn() }));

import ChatPanel from '../ChatPanel';

const sendMessage = async (prompt: string): Promise<void> => {
  fireEvent.change(document.getElementById('chatTextarea')!, { target: { value: prompt } });
  await act(async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
  });
};

beforeEach(() => {
  state.streamChat.mockReset();
  state.config.mergedConfig = { chat: { model: 'LambdaHook' } };
  // What the processor sends on the hook path: a status, then the whole reply in one event.
  state.streamChat.mockImplementation(async ({ body, onEvent }) => {
    onEvent({
      sessionId: body.sessionId,
      method: 'assistant_status',
      status: 'CALLING_MODEL',
      content: 'Querying the configured Lambda function…',
    });
    onEvent({
      sessionId: body.sessionId,
      method: 'assistant_final',
      status: 'COMPLETE',
      content: 'The total is 42.',
      modelId: 'LambdaHook',
      isProcessing: false,
    });
  });
});

describe('the chat panel on a profile that sends chat to its Lambda function', () => {
  it('shows the function in place of the model picker', () => {
    renderWithIntl(<ChatPanel objectKey="in/a.pdf" configVersion="v2" />);

    expect(createWrapper().findSelect()).toBeNull();
    expect(screen.getByText('Custom Lambda function (LambdaHook)')).toBeInTheDocument();
    expect(
      screen.getByText('Set by configuration profile "v2". Each answer appears when the function returns it, not word by word.'),
    ).toBeInTheDocument();
  });

  it('names no model in the request and shows the reply the function returns', async () => {
    renderWithIntl(<ChatPanel objectKey="in/a.pdf" configVersion="v2" />);

    await sendMessage('What is the total?');

    expect(state.streamChat).toHaveBeenCalledTimes(1);
    expect(state.streamChat.mock.calls[0][0].body).toMatchObject({ s3Uri: 'in/a.pdf', modelId: '' });
    expect(screen.getByText('The total is 42.')).toBeInTheDocument();
    expect(screen.getByText(/LambdaHook$/)).toBeInTheDocument();
    expect(createWrapper().findStatusIndicator()).toBeNull();
  });
});

describe('the chat panel on a profile with a Bedrock chat model', () => {
  it('keeps the picker, without the LambdaHook entry, and sends the picked model', async () => {
    state.config.mergedConfig = { chat: { model: 'model-a' } };
    state.streamChat.mockImplementation(async () => undefined);
    renderWithIntl(<ChatPanel objectKey="in/a.pdf" configVersion="v2" />);

    const select = createWrapper().findSelect()!;
    expect(select).not.toBeNull();
    select.openDropdown();
    const options = select
      .findDropdown()
      .findOptions()
      .map((o) => o.getElement().textContent);
    expect(options).toEqual(['model-a', 'model-b']);

    await sendMessage('What is the total?');
    expect(state.streamChat.mock.calls[0][0].body).toMatchObject({ modelId: 'model-a' });
  });
});
