// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The pages AuthRoutes itself guards, rendered for real (a real router, the real
 * AuthRoutes and RequireRole; only the pages are stand-ins). What has to hold: Agent Chat
 * (/agentchat) and Document Analytics (/documents/agents) open for the groups PAGE_ACCESS
 * names, Admin, Author and Viewer, and show anyone else, a Reviewer above all, whose
 * navigation offers neither, the access notice instead of a page whose reads are refused.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const roleRef = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));

vi.mock('../../hooks/use-user-role', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../hooks/use-user-role')>()),
  default: () => roleRef.current,
}));
vi.mock('@aws-amplify/ui-react', () => ({
  useAuthenticator: () => ({ signOut: vi.fn() }),
  Button: ({ children }: { children?: React.ReactNode }) => <button type="button">{children}</button>,
}));
vi.mock('../../contexts/app', () => ({ default: () => ({ currentCredentials: { accessKeyId: 'AKIA' } }) }));
vi.mock('../../hooks/use-parameter-store', () => ({ default: () => ({ SomeSetting: 'x' }) }));
vi.mock('../../contexts/inbox', () => ({ InboxProvider: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock('../../contexts/review-work', () => ({ ReviewWorkProvider: ({ children }: { children: React.ReactNode }) => <>{children}</> }));

vi.mock('../DocumentEditRoute', () => ({ default: () => <div /> }));
vi.mock('../MyWorkRoutes', () => ({ default: () => <div /> }));
vi.mock('../InboxRoutes', () => ({ default: () => <div /> }));
vi.mock('../ReviewQueuesRoutes', () => ({ default: () => <div /> }));
vi.mock('../DocumentsQueryRoutes', () => ({ default: () => <div /> }));
vi.mock('../DocumentsAnalyticsRoutes', () => ({ default: () => <div data-testid="document-agents" /> }));
vi.mock('../TestStudioRoutes', () => ({ default: () => <div /> }));
vi.mock('../AgentChatRoutes', () => ({ default: () => <div data-testid="agent-chat" /> }));
vi.mock('../FeaturesRoutes', () => ({ default: () => <div /> }));
vi.mock('../DocumentsRoutes', () => ({ default: () => <div data-testid="documents-app" /> }));
vi.mock('../../pages/WelcomePage', () => ({ default: () => <div /> }));
vi.mock('../../components/agent-chat/QuickStartWidget', () => ({ default: () => <div /> }));

import AuthRoutes from '../AuthRoutes';
import { APP_GROUPS } from '../../hooks/use-user-role';
import { PAGE_ACCESS } from '../page-roles';

const NOTICE = "You don't have access to this page";

const roleOf = (groups: string[]) => ({
  loading: false,
  hasNoRole: false,
  sessionError: false,
  groups,
  isReviewer: groups.includes('Reviewer'),
  isReviewerOnly: groups.includes('Reviewer') && !groups.some((g) => ['Admin', 'Author', 'Viewer'].includes(g)),
  isAnnotatorOnly: groups.length === 1 && groups[0] === 'Annotator',
});

const renderAt = (path: string) =>
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={[path]}>
        <AuthRoutes redirectParam="" />
      </MemoryRouter>
    </IntlProvider>,
  );

beforeEach(() => {
  document.body.innerHTML = '';
  localStorage.setItem('idp-welcome-dismissed', 'true');
});

const PAGES = [
  ['agentChat', '/agentchat', 'agent-chat'],
  ['documentAgents', '/documents/agents', 'document-agents'],
] as const;

// The Annotator-only shell routes neither page at all (AuthRoutes.annotatorShell.test.tsx).
const FULL_SHELL_GROUPS = APP_GROUPS.filter((g) => g !== 'Annotator');

describe('pages AuthRoutes guards', () => {
  const cells = PAGES.flatMap(([page, path, testId]) => FULL_SHELL_GROUPS.map((group) => [page, path, testId, group] as const));
  it.each(cells)('%s (%s, %s) for a user in %s alone', (page, path, testId, group) => {
    roleRef.current = roleOf([group]);
    renderAt(path);
    if ((PAGE_ACCESS[page].roles as readonly string[]).includes(group)) {
      expect(screen.getByTestId(testId)).toBeTruthy();
    } else {
      expect(screen.queryByTestId(testId)).toBeNull();
      expect(screen.getByText(NOTICE)).toBeTruthy();
    }
  });

  it.each(PAGES)('%s is refused to a Reviewer + Annotator user', (_page, path, testId) => {
    roleRef.current = roleOf(['Reviewer', 'Annotator']);
    renderAt(path);
    expect(screen.queryByTestId(testId)).toBeNull();
    expect(screen.getByText(NOTICE)).toBeTruthy();
  });

  it.each(PAGES)('%s opens for a Viewer + Reviewer user', (_page, path, testId) => {
    roleRef.current = roleOf(['Viewer', 'Reviewer']);
    renderAt(path);
    expect(screen.getByTestId(testId)).toBeTruthy();
  });
});
