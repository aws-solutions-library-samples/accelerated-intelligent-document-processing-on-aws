// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A document's profile links to its Configuration page only for a caller who opens that
 * page. What has to hold: the Document Details field and the Document List's profile
 * column give the name as a link to an Admin, Author or Viewer (and to anyone holding
 * one of those among other groups), as text to a Reviewer or an Annotator holding none
 * of them, whom the route would show the access notice, and a profile missing from the
 * list is struck through for everyone.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const roleRef = vi.hoisted(() => ({ current: { groups: [] as string[] } }));
vi.mock('../../../hooks/use-user-role', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../hooks/use-user-role')>()),
  default: () => roleRef.current,
}));

import { DocumentAttributes } from '../DocumentPanel';
import { COLUMN_DEFINITIONS_MAIN, type MappedDocument } from '../../document-list/documents-table-config';
import { formatConfigVersionLink } from '../../test-studio/utils/configVersionUtils';
import { CONFIGURATION_ROLES } from '../../../routes/page-roles';

const VERSIONS = [{ versionName: 'lending' }];

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const linkTo = (name: string): HTMLAnchorElement | null => screen.queryByText(name)?.closest('a') ?? null;

beforeEach(() => {
  document.body.innerHTML = '';
});

const LINKED: string[][] = [['Admin'], ['Author'], ['Viewer'], ['Reviewer', 'Viewer'], ['Annotator', 'Author']];
const TEXT: string[][] = [['Reviewer'], ['Annotator'], ['Reviewer', 'Annotator']];

describe('the Document Details profile field', () => {
  const doc = { objectKey: 'in/a.pdf', objectStatus: 'COMPLETED', configVersion: 'lending' } as never;

  it.each(LINKED)('links the profile for a user in %s', (...groups) => {
    roleRef.current = { groups };
    render(<DocumentAttributes item={doc} versions={VERSIONS} />, { wrapper: English });
    expect(linkTo('lending')?.getAttribute('href')).toBe('#/documents/config/lending');
  });

  it.each(TEXT)('gives the profile as text for a user in %s', (...groups) => {
    roleRef.current = { groups };
    render(<DocumentAttributes item={doc} versions={VERSIONS} />, { wrapper: English });
    expect(screen.getByText('lending')).toBeTruthy();
    expect(linkTo('lending')).toBeNull();
  });
});

describe("the Document List's profile column", () => {
  const cell = (linkConfiguration: boolean) => {
    const column = COLUMN_DEFINITIONS_MAIN(VERSIONS, 'PRODUCTION', false, undefined, linkConfiguration).find(
      (c) => c.id === 'configVersion',
    )!;
    return column.cell({ objectKey: 'in/a.pdf', configVersion: 'lending' } as MappedDocument);
  };

  it('links the profile when the caller opens Configuration', () => {
    render(<>{cell(true)}</>);
    expect(linkTo('lending')?.getAttribute('href')).toBe('#/documents/config/lending');
  });

  it('gives the profile as text when they do not', () => {
    render(<>{cell(false)}</>);
    expect(screen.getByText('lending')).toBeTruthy();
    expect(linkTo('lending')).toBeNull();
  });
});

describe('formatConfigVersionLink', () => {
  it('strikes through a profile missing from the list, linked or not', () => {
    for (const linked of [true, false]) {
      document.body.innerHTML = '';
      render(<>{formatConfigVersionLink('gone', VERSIONS, undefined, 3, linked)}</>);
      expect(screen.getByText('gone r3').getAttribute('style')).toContain('line-through');
    }
  });

  it('keeps the revision suffix on the text form', () => {
    expect(formatConfigVersionLink('lending', VERSIONS, undefined, 7, false)).toBe('lending r7');
  });

  it('links for exactly the roles that open the Configuration page', () => {
    expect([...CONFIGURATION_ROLES].sort()).toEqual(['Admin', 'Author', 'Viewer']);
  });
});
