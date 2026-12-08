// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Welcome page under `ko`: with a small fixture catalog the heading, the tour and console
 * buttons and the configuration hint read Korean. The hint keeps its bold question and its link,
 * and the Korean attaches the particle `에서` to the link's text with no space, as the catalog
 * writes it; the `>` of the navigation path stays. The landing page's dismiss link reads Korean
 * too.
 */

import React from 'react';
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import WelcomeContent from '../WelcomeContent';

vi.mock('../../../contexts/settings', () => ({
  default: () => ({ settings: {} }),
}));
vi.mock('../../../hooks/use-user-role', () => ({
  // An Admin: the setup hints show only to the roles that may open the pages they link.
  default: () => ({ isAnnotatorOnly: false, groups: ['Admin'] }),
}));

/** The strings the assertions read, as `ko.json` holds them; the rest fall back to English. */
const KO = {
  'welcome.page.title': 'GenAI IDP에 오신 것을 환영합니다',
  'welcome.page.takeTour': '둘러보기',
  'welcome.page.enterConsole': 'IDP 콘솔 열기',
  'welcome.page.haveConfigHint': '<b>이미 구성이 있나요?</b> <link>구성 > 구성 보기/편집</link>에서 검토하거나 업데이트하세요.',
  'welcome.page.dismiss': '다시 표시 안 함',
};

const Korean = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="ko" defaultLocale="en" messages={KO}>
    {children}
  </IntlProvider>
);

const renderWelcome = (props: React.ComponentProps<typeof WelcomeContent> = {}) =>
  render(
    <MemoryRouter>
      <WelcomeContent {...props} />
    </MemoryRouter>,
    { wrapper: Korean },
  );

/** The hint paragraph that opens with `question` in bold. */
const hintOpening = (question: string): HTMLElement => {
  const bold = screen.getByText(question);
  expect(bold.tagName).toBe('B');
  return bold.parentElement as HTMLElement;
};

describe('the Welcome page under ko', () => {
  it('reads its heading and buttons from the Korean catalog', () => {
    renderWelcome();

    expect(screen.getByRole('heading', { name: 'GenAI IDP에 오신 것을 환영합니다' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '둘러보기' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'IDP 콘솔 열기' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Welcome to GenAI IDP' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Take the tour' })).toBeNull();
  });

  it('keeps the hint’s bold question and link, the particle attached to the link', () => {
    renderWelcome();

    const hint = hintOpening('이미 구성이 있나요?');
    const link = within(hint).getByText('구성 > 구성 보기/편집');
    expect(link.closest('a')).not.toBeNull();
    expect(hint.textContent).toBe('이미 구성이 있나요? 구성 > 구성 보기/편집에서 검토하거나 업데이트하세요.');
    expect(screen.queryByText('Already have a config?')).toBeNull();
  });

  it('offers the landing page’s dismiss link in Korean', () => {
    renderWelcome({ showDismiss: true });

    expect(screen.getByText('다시 표시 안 함').closest('a')).not.toBeNull();
    expect(screen.queryByText("Don't show this again")).toBeNull();
  });
});
