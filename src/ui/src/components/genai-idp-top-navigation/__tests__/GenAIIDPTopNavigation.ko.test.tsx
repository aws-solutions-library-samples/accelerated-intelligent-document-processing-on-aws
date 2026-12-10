// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The top navigation under `ko` with a small fixture catalog: the user label with its role, the
 * feedback menu's accessible name and the sign-out item read Korean, the language menu lists
 * `한국어` under its own name with its Korean tooltip and accessible label, and the document's
 * `lang` is `ko`, the hook `:lang(ko)` styling hangs on. What is Korean about the user label: the
 * parenthesis attaches to the name with no space (`Alice(관리자)`), as the Korean rules write it.
 */
import React from 'react';
import { fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import GenAIIDPTopNavigation from '../GenAIIDPTopNavigation';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../contexts/app', () => ({ default: () => ({ user: { username: 'alice' } }) }));
vi.mock('../../../contexts/settings', () => ({ default: () => ({ settings: {} }) }));
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({
    isAdmin: true,
    isAuthor: false,
    isReviewer: false,
    isViewer: false,
    isAnnotator: false,
    isAnnotatorOnly: false,
    loading: false,
  }),
}));
vi.mock('../../../hooks/use-user-display-name', () => ({ default: () => ({ displayName: 'Alice', loading: false }) }));
vi.mock('../../../hooks/use-deployment-context', () => ({ default: () => ({}) }));
vi.mock('../../../hooks/use-inbox', () => ({
  default: () => ({ unreadCount: 0, recent: [], loaded: true, markMessages: vi.fn(), markAllRead: vi.fn() }),
}));

/** The strings the assertions read, as `ko.json` holds them; the rest fall back to English. */
const KO = {
  'topNavigation.overflowMenuTriggerText': '더 보기',
  'topNavigation.user.signOut': '로그아웃',
  'topNavigation.role.admin': '관리자',
  'topNavigation.user.withRole': '{user}({role})',
  'topNavigation.feedback.ariaLabel': '피드백 및 문제 보고',
  'i18n.switcher.label': '언어',
  'i18n.switcher.ariaLabel': '언어, 현재 {language}',
};
const KO_LOCALE = { locale: 'ko', enabledLocales: ['en', 'fr-CA', 'ko'], messages: KO } as const;

/**
 * Open a menu by its label. `hidden: true` because, unmeasured under jsdom, the top navigation
 * keeps both of its responsive variants aria-hidden; the roles are rendered all the same.
 */
const openMenu = (label: string): void => {
  fireEvent.click(screen.getAllByRole('button', { name: label, hidden: true })[0]);
};

describe('the top navigation under ko', () => {
  afterEach(() => {
    window.localStorage.clear();
    document.documentElement.lang = '';
  });

  it('reads its text from the Korean catalog, the role in parentheses attached to the name', async () => {
    renderWithIntl(<GenAIIDPTopNavigation />, KO_LOCALE);
    // Awaited: the catalog arrives asynchronously, as the chunk does in the browser.
    expect((await screen.findAllByText('Alice(관리자)')).length).toBeGreaterThan(0);
    expect(screen.queryAllByText('Alice (Admin)')).toEqual([]);
    expect(screen.getAllByLabelText('피드백 및 문제 보고').length).toBeGreaterThan(0);
    expect(screen.queryAllByLabelText('Feedback and issue reporting')).toEqual([]);
    openMenu('Alice(관리자)');
    expect((await screen.findAllByText('로그아웃')).length).toBeGreaterThan(0);
    expect(screen.queryAllByText('Sign out')).toEqual([]);
  });

  it('lists Korean under its own name in the language menu, with the menu’s own strings in Korean', async () => {
    renderWithIntl(<GenAIIDPTopNavigation />, KO_LOCALE);
    // The trigger shows the current language by its own name from the first render; its
    // accessible label turns Korean once the catalog has arrived.
    expect(screen.getAllByText('한국어').length).toBeGreaterThan(0);
    expect((await screen.findAllByLabelText('언어, 현재 한국어')).length).toBeGreaterThan(0);
    expect(screen.queryAllByLabelText('Language, currently 한국어')).toEqual([]);
    openMenu('언어, 현재 한국어');
    const korean = await screen.findByRole('menuitemcheckbox', { name: '한국어', hidden: true });
    expect(korean).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByRole('menuitemcheckbox', { name: 'English', hidden: true })).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByRole('menuitemcheckbox', { name: 'Français (Canada)', hidden: true })).toHaveAttribute('aria-checked', 'false');
  });

  it('sets the document language to ko, which the Korean word-break rule hangs on', () => {
    renderWithIntl(<GenAIIDPTopNavigation />, KO_LOCALE);
    expect(document.documentElement.lang).toBe('ko');
  });
});
