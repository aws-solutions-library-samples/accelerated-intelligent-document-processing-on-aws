// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// Restoring a revision of `default` or of a stack-managed profile is Admin-only,
// because a restore rewrites the profile and those profiles are written by Admins
// only. The server refuses it to anyone else; the panel does not offer it.

import React from 'react';
import { act, render } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const role = { isAdmin: false, canWrite: true };

// One object for every render, so the panel's effects see stable callbacks.
const revisionsHook = {
  revisions: [
    { revision: 2, published: true, createdAt: '2026-01-02T00:00:00Z', createdBy: 'a', sizeBytes: 10 },
    { revision: 1, published: false, createdAt: '2026-01-01T00:00:00Z', createdBy: 'a', sizeBytes: 10 },
  ],
  profileMatchesPublished: true,
  loading: false,
  error: null,
  setError: vi.fn(),
  loadRevisions: vi.fn(),
  fetchRevisionConfig: vi.fn(),
  restoreRevision: vi.fn(),
  labelRevision: vi.fn(),
  deleteRevision: vi.fn(),
};

vi.mock('@monaco-editor/react', () => ({ default: () => null }));
vi.mock('../ConfigurationComparison', () => ({ default: () => null }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => role }));
vi.mock('../../../hooks/use-config-profile-revisions', () => ({ default: () => revisionsHook }));

import ConfigRevisionHistoryPanel from '../ConfigRevisionHistoryPanel';

const restoreDisabled = (adminOnly: boolean): boolean => {
  const { container } = render(
    <IntlProvider locale="en" messages={{}}>
      <ConfigRevisionHistoryPanel profileName="p" visible onDismiss={() => undefined} adminOnly={adminOnly} />
    </IntlProvider>,
  );
  const table = createWrapper(container.ownerDocument.body).findTable()!;
  // Row 2 is r1, which is not the current revision, so only the role decides.
  const menu = table.findBodyCell(2, 7)!.findButtonDropdown()!;
  act(() => menu.openDropdown());
  const item = menu.findItemById('restore')!.getElement();
  return item.matches('[aria-disabled="true"]') || item.querySelector('[aria-disabled="true"]') !== null;
};

describe('Restore on a profile only an Admin writes', () => {
  beforeEach(() => {
    document.body.innerHTML = '';
  });

  it('is not offered to an Author', () => {
    role.isAdmin = false;
    expect(restoreDisabled(true)).toBe(true);
  });

  it('is offered to an Author on an ordinary profile', () => {
    role.isAdmin = false;
    expect(restoreDisabled(false)).toBe(false);
  });

  it('is offered to an Admin', () => {
    role.isAdmin = true;
    expect(restoreDisabled(true)).toBe(false);
  });
});
