// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React from 'react';
import { act, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { IntlProvider } from 'react-intl';
import { afterEach, describe, expect, it, vi } from 'vitest';

import QuickStartWidget, { DOCKED_BODY_CLASS, DOCKED_RESERVE_PROPERTY, dockedReserve } from '../QuickStartWidget';
import { WELCOME_PATH } from '../../../routes/constants';

vi.mock('../../../contexts/agentChat', () => ({
  AgentChatProvider: ({ initialMode, children }: { initialMode: string; children: React.ReactNode }) => (
    <div data-testid="agent-chat-provider" data-mode={initialMode}>
      {children}
    </div>
  ),
  useAgentChatContext: () => ({ agentChatState: { mode: 'quick_start' } }),
}));
vi.mock('../AgentChatLayout', () => ({
  default: () => <div data-testid="agent-chat-layout" />,
}));

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const renderAt = (path: string) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <QuickStartWidget />
    </MemoryRouter>,
    { wrapper: English },
  );

describe('QuickStartWidget', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it('renders nothing when the stack turns the widget off', () => {
    vi.stubEnv('VITE_ENABLE_QUICK_START_WIDGET', 'false');
    const { container } = renderAt('/documents');
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing on the Welcome page, which has its own Quick Start entry', () => {
    vi.stubEnv('VITE_ENABLE_QUICK_START_WIDGET', 'true');
    const { container } = renderAt(WELCOME_PATH);
    expect(container).toBeEmptyDOMElement();
  });

  it('opens a Quick Start chat when an entry point asks for it', () => {
    vi.stubEnv('VITE_ENABLE_QUICK_START_WIDGET', 'true');
    renderAt('/documents');
    expect(screen.queryByTestId('agent-chat-provider')).toBeNull();

    act(() => {
      window.dispatchEvent(new CustomEvent('openQuickStart'));
    });

    expect(screen.getByTestId('agent-chat-provider')).toHaveAttribute('data-mode', 'quick_start');
    expect(screen.getByTestId('agent-chat-layout')).toBeInTheDocument();
    expect(screen.getByRole('dialog', { name: 'Assistant' })).toHaveTextContent('Quick Start');
  });

  // The open panel covered the Documents list's Status and Configuration columns (#3062).
  describe('the room the open panel keeps on the page', () => {
    const PANEL = { w: 550, h: 680 };
    const RIGHT = { corner: 'br' as const, dx: 24, dy: 24 };

    afterEach(() => {
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1024 });
      localStorage.clear();
    });

    it('is its width and margins while open in a right corner of a wide window', () => {
      expect(dockedReserve('open', RIGHT, PANEL, 1920)).toBe(550 + 24 + 24);
    });

    it('is none while minimized or closed, pinned left, or on a window too narrow to share', () => {
      expect(dockedReserve('minimized', RIGHT, PANEL, 1920)).toBe(0);
      expect(dockedReserve('closed', RIGHT, PANEL, 1920)).toBe(0);
      expect(dockedReserve('open', { ...RIGHT, corner: 'tl' }, PANEL, 1920)).toBe(0);
      expect(dockedReserve('open', RIGHT, PANEL, 1280)).toBe(0);
    });

    it('is put on the page while the panel is open and taken off when it closes', () => {
      vi.stubEnv('VITE_ENABLE_QUICK_START_WIDGET', 'true');
      Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1920 });
      renderAt('/documents');
      expect(document.body).not.toHaveClass(DOCKED_BODY_CLASS);

      act(() => {
        window.dispatchEvent(new CustomEvent('openQuickStart'));
      });
      expect(document.body).toHaveClass(DOCKED_BODY_CLASS);
      expect(document.body.style.getPropertyValue(DOCKED_RESERVE_PROPERTY)).toBe('598px');

      act(() => {
        screen.getByRole('button', { name: 'Minimize' }).click();
      });
      expect(document.body).not.toHaveClass(DOCKED_BODY_CLASS);
      expect(document.body.style.getPropertyValue(DOCKED_RESERVE_PROPERTY)).toBe('');
    });
  });
});
