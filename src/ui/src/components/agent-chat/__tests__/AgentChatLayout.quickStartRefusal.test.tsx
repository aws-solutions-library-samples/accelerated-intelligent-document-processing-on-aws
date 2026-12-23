// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The note Quick Start sends its agent when documents are attached says what happened
 * to them. Discovery can be refused at its start (a hook-only `default` that the new
 * Quick Start profile follows, or a policy that could not be confirmed for a moment),
 * and the agent must then not be told that discovery is running.
 */
import React from 'react';
import { fireEvent, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { MemoryRouter } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const state = vi.hoisted(() => ({
  chat: {
    messages: [] as unknown[],
    isLoading: false,
    waitingForResponse: false,
    error: null,
    sendMessage: vi.fn(),
    setOptIn: vi.fn(),
    clearError: vi.fn(),
    clearChat: vi.fn(),
    loadChatSession: vi.fn(),
  },
  app: { user: { username: 'tester' } },
  versions: { versions: [] as unknown[], setActiveVersion: vi.fn(), fetchVersions: vi.fn() },
  upload: { startUpload: vi.fn(), uploading: false, status: null },
  deployment: {},
}));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../../hooks/use-agent-chat', () => ({ default: () => state.chat }));
vi.mock('../../../contexts/app', () => ({ default: () => state.app }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => state.versions }));
vi.mock('../../../hooks/use-active-profile-hook-only', () => ({ default: () => false }));
vi.mock('../useQuickStartUpload', () => ({ default: vi.fn(() => state.upload) }));
vi.mock('../AgentChatHistoryDropdown', () => ({ default: () => null }));
vi.mock('../../../hooks/use-deployment-context', () => ({ default: () => state.deployment }));

import AgentChatLayout from '../AgentChatLayout';
import { AgentChatProvider } from '../../../contexts/agentChat';

const page = (
  <MemoryRouter>
    <AgentChatProvider initialMode="quick_start">
      <AgentChatLayout />
    </AgentChatProvider>
  </MemoryRouter>
);

const pdf = (name: string) => new File([new Uint8Array([37, 80, 68, 70])], name, { type: 'application/pdf' });

const attachAndSend = (files: File[]) => {
  const wrapper = createWrapper(document.body);
  const input = wrapper.findFileInput()!.findNativeInput().getElement();
  fireEvent.change(input, { target: { files } });
  const box = wrapper.findPromptInput()!.findNativeTextarea().getElement();
  fireEvent.change(box, { target: { value: 'Set this up for these' } });
  fireEvent.keyDown(box, { key: 'Enter' });
};

const sentNote = async (): Promise<string> => {
  await waitFor(() => expect(state.chat.sendMessage).toHaveBeenCalled());
  return String(state.chat.sendMessage.mock.calls[0][0]);
};

beforeEach(() => {
  state.chat.sendMessage.mockReset();
  state.chat.sendMessage.mockResolvedValue(undefined);
  state.upload.startUpload.mockReset();
});

describe('the note sent with attached documents', () => {
  it('says discovery is running when it started', async () => {
    state.upload.startUpload.mockResolvedValue({ started: true });
    renderWithIntl(page);
    attachAndSend([pdf('a.pdf'), pdf('b.pdf')]);

    const note = await sentNote();
    expect(note).toContain('multi-document Discovery is now running');
  });

  it('says discovery did not start, and why, when it was refused', async () => {
    const reason = "Multi-document discovery did not run: the profile follows 'default', which is hook-only.";
    state.upload.startUpload.mockResolvedValue({ started: false, message: reason, reason, retryable: false });
    renderWithIntl(page);
    attachAndSend([pdf('a.pdf'), pdf('b.pdf')]);

    const note = await sentNote();
    expect(note).not.toContain('is now running');
    expect(note).toContain('did not start on them');
    expect(note).toContain(reason);
    expect(note).not.toContain('sending the documents again');
  });

  it('sends the prompt once when Enter is pressed again while the upload starts', async () => {
    let finish: (value: unknown) => void = () => undefined;
    state.upload.startUpload.mockReturnValue(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    renderWithIntl(page);
    attachAndSend([pdf('a.pdf'), pdf('b.pdf')]);
    const box = createWrapper(document.body).findPromptInput()!.findNativeTextarea().getElement();
    fireEvent.change(box, { target: { value: 'Set this up for these' } });
    fireEvent.keyDown(box, { key: 'Enter' });
    finish({ started: true });

    await sentNote();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(state.chat.sendMessage).toHaveBeenCalledTimes(1);
  });

  it('says a retry can succeed when the refusal is retryable, and keeps the documents attached', async () => {
    state.upload.startUpload.mockResolvedValue({
      started: false,
      message: 'Try again in a moment.',
      reason: 'could not confirm the model-routing policy; retry.',
      retryable: true,
    });
    renderWithIntl(page);
    attachAndSend([pdf('a.pdf'), pdf('b.pdf')]);

    const note = await sentNote();
    expect(note).not.toContain('is now running');
    expect(note).toContain('sending the documents again in a moment can succeed');
    await waitFor(() => expect(createWrapper(document.body).findFileTokenGroup()).not.toBeNull());
  });
});
