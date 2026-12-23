// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The agent chat and Quick Start while the active configuration profile is hook-only:
 * their agents have no hook path and the chat routes refuse them, so the page says why
 * and offers nothing to send (no suggested prompts, a disabled message box, and Enter
 * sends nothing). Otherwise the page is as it was.
 */
import React from 'react';
import { fireEvent, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import createChatWrapper from '@cloudscape-design/chat-components/test-utils/dom';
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
  hookOnly: false,
}));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../../hooks/use-agent-chat', () => ({ default: () => state.chat }));
vi.mock('../../../contexts/app', () => ({ default: () => state.app }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => state.versions }));
vi.mock('../../../hooks/use-active-profile-hook-only', () => ({ default: () => state.hookOnly }));
vi.mock('../useQuickStartUpload', () => ({ default: vi.fn(() => state.upload) }));
vi.mock('../AgentChatHistoryDropdown', () => ({ default: () => null }));
vi.mock('../../../hooks/use-deployment-context', () => ({ default: () => state.deployment }));

import AgentChatLayout from '../AgentChatLayout';
import { AgentChatProvider } from '../../../contexts/agentChat';

const page = (mode: 'chat' | 'quick_start'): React.JSX.Element => (
  <MemoryRouter>
    <AgentChatProvider initialMode={mode}>
      <AgentChatLayout />
    </AgentChatProvider>
  </MemoryRouter>
);
const promptInput = () => createWrapper(document.body).findPromptInput()!;
const typeAndPressEnter = (text: string) => {
  const box = promptInput().findNativeTextarea().getElement();
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: 'Enter' });
};

beforeEach(() => {
  state.hookOnly = false;
  state.chat.sendMessage.mockReset();
  state.chat.sendMessage.mockResolvedValue(undefined);
});

describe('the agent chat while the active profile is hook-only', () => {
  it('says why and offers nothing to send', () => {
    state.hookOnly = true;
    renderWithIntl(page('chat'));

    expect(screen.getByTestId('hook-only-agent_companion_chat').textContent).toContain(
      'The agent chat is turned off because the active configuration profile is hook-only',
    );
    expect(createChatWrapper(document.body).findSupportPromptGroup()).toBeNull();
    expect(promptInput().findNativeTextarea().getElement()).toBeDisabled();
    typeAndPressEnter('What capabilities do you have?');
    expect(state.chat.sendMessage).not.toHaveBeenCalled();
  });

  it('gives Quick Start its own reason', () => {
    state.hookOnly = true;
    renderWithIntl(page('quick_start'));

    expect(screen.getByTestId('hook-only-quick_start').textContent).toContain('Quick Start is turned off');
    expect(promptInput().findNativeTextarea().getElement()).toBeDisabled();
  });

  it('is unchanged when the active profile is not hook-only', () => {
    renderWithIntl(page('chat'));

    expect(screen.queryByTestId('hook-only-agent_companion_chat')).toBeNull();
    expect(createChatWrapper(document.body).findSupportPromptGroup()).not.toBeNull();
    expect(promptInput().findNativeTextarea().getElement()).not.toBeDisabled();
  });
});
