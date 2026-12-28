// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The chat panel on the REST polling path (no streaming URL, as in GovCloud) when the
 * document's profile sends chat to its Lambda function: the request names no model, and
 * the reply the processor stored is shown once the poll finds it, labelled with the hook.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const state = vi.hoisted(() => ({
  graphql: vi.fn(),
  poll: vi.fn(),
  config: {
    schema: { properties: { chat: { properties: { model: { enum: ['LambdaHook', 'model-a'] } } } } },
    mergedConfig: { chat: { model: 'LambdaHook' } },
  },
  creds: { currentCredentials: null },
}));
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

beforeEach(() => {
  state.graphql.mockReset();
  state.graphql.mockResolvedValue({ data: {} });
  state.poll.mockReset();
  state.poll.mockResolvedValue({ content: 'The total is 42.' });
});

describe('the chat panel on the polling path with a Lambda function', () => {
  it('names no model in the request and shows the stored reply', async () => {
    renderWithIntl(<ChatPanel objectKey="in/a.pdf" configVersion="v2" />);

    fireEvent.change(document.getElementById('chatTextarea')!, { target: { value: 'What is the total?' } });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    });

    await waitFor(() => expect(screen.getByText('The total is 42.')).toBeInTheDocument());
    expect(state.graphql).toHaveBeenCalledTimes(1);
    expect(state.graphql.mock.calls[0][0].variables).toMatchObject({ s3Uri: 'in/a.pdf', modelId: '', locale: 'en' });
    expect(screen.getByText(/LambdaHook$/)).toBeInTheDocument();
  });
});
