// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The notices shown around the app under `ko`: with a small fixture catalog the session error,
 * the no-role notice and the access-denied notice of RequireRole read Korean, the reload button
 * of both session notices among them, and the denied notice's link still points home. The
 * no-role paragraph reads the catalog's Korean in one piece, the role names translated as the
 * glossary has them (관리자, 작성자, 검토자, 주석 작성자, 뷰어).
 */

import React from 'react';
import { render, screen, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import { onIntlError } from '../../i18n/LocaleProvider';
import RequireRole from '../RequireRole';
import { NoRoleAssigned, SessionError } from '../SessionStates';

// A Viewer, so a page gated on Admin is refused.
vi.mock('../../hooks/use-user-role', () => ({ default: () => ({ groups: ['Viewer'], loading: false }) }));

/** The strings the assertions read, as `ko.json` holds them; the rest fall back to English. */
const KO = {
  'routes.session.noRoleHeader': '계정에 아직 액세스 권한이 부여되지 않았습니다',
  'routes.session.noRoleBody':
    '로그인했지만 계정에 아직 역할이 부여되지 않아 볼 수 있는 항목이 없습니다. 관리자에게 관리자, 작성자, 검토자, 주석 작성자 또는 뷰어 역할 중 하나를 부여해 달라고 요청하세요. 조직의 자체 자격 증명 공급자를 통해 로그인하는 경우 역할은 이 애플리케이션이 아니라 해당 공급자의 그룹 멤버십에서 결정됩니다. 역할이 부여되면 이 페이지를 다시 로드하세요.',
  'routes.session.reloadPage': '페이지 다시 로드',
  'routes.session.signOut': '로그아웃',
  'routes.session.errorHeader': '세션을 설정할 수 없음',
  'routes.requireRole.header': '이 페이지에 대한 액세스 권한이 없습니다',
  'routes.requireRole.homeLink': '내 홈 페이지로 이동',
};

const Korean = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="ko" defaultLocale="en" messages={KO} onError={onIntlError}>
    {children}
  </IntlProvider>
);

/** The alert whose header reads `header`. */
const alertHeaded = (header: string): HTMLElement => {
  const alert = createWrapper(document.body)
    .findAllAlerts()
    .find((a) => a.findHeader()?.getElement().textContent === header);
  expect(alert).toBeDefined();
  return alert!.getElement();
};

describe('the session and access notices under ko', () => {
  it('read their text from the Korean catalog', () => {
    render(
      <>
        <SessionError onRetry={() => undefined} />
        <NoRoleAssigned onSignOut={() => undefined} />
        <RequireRole roles={['Admin']}>
          <div>the gated page</div>
        </RequireRole>
      </>,
      { wrapper: Korean },
    );

    expect(screen.getByText('세션을 설정할 수 없음')).toBeInTheDocument();
    expect(screen.getByText('계정에 아직 액세스 권한이 부여되지 않았습니다')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '로그아웃' })).toBeInTheDocument();
    expect(screen.getByText('이 페이지에 대한 액세스 권한이 없습니다')).toBeInTheDocument();
    expect(screen.queryByText('Could not establish your session')).toBeNull();
    expect(screen.queryByText('Your account has not been granted access yet')).toBeNull();
    expect(screen.queryByText("You don't have access to this page")).toBeNull();

    // Both session notices offer the reload, through the one message.
    expect(within(alertHeaded('세션을 설정할 수 없음')).getByRole('button', { name: '페이지 다시 로드' })).toBeInTheDocument();
    expect(
      within(alertHeaded('계정에 아직 액세스 권한이 부여되지 않았습니다')).getByRole('button', {
        name: '페이지 다시 로드',
      }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: '페이지 다시 로드' })).toHaveLength(2);

    // The denied notice still sends the user home, and the page stays unmounted.
    expect(screen.getByRole('link', { name: '내 홈 페이지로 이동' })).toHaveAttribute('href', '#/');
    expect(screen.queryByText('the gated page')).toBeNull();
  });

  it('reads the no-role paragraph in one piece, the role names in Korean', () => {
    render(<NoRoleAssigned />, { wrapper: Korean });

    expect(createWrapper(document.body).findAlert()!.findContent().getElement().textContent).toBe(KO['routes.session.noRoleBody']);
  });
});
