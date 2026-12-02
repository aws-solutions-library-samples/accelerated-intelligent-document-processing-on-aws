// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The layout's breadcrumbs under `ko`: the crumbs and the landmark's name (`이동 경로`, the
 * Cloudscape Korean term for breadcrumbs) come from the catalog of the active locale, whichever
 * module builds the trail (the layout itself, the document list's shared items, an area's own
 * module), and every href is the one `en` gives.
 */

import { render, screen } from '@testing-library/react';
import React from 'react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { IntlProvider } from 'react-intl';
import { describe, expect, it } from 'vitest';

import Breadcrumbs from '../breadcrumbs';
import { DEFAULT_PATH, DOCUMENTS_PATH } from '../../../routes/constants';

/** The strings the assertions read, as `ko.json` holds them; the rest fall back to English. */
const KO = {
  'breadcrumbs.layout.root': '문서 처리',
  'breadcrumbs.layout.extensions': '확장 기능',
  'breadcrumbs.layout.ariaLabel': '이동 경로',
  'breadcrumbs.page.capacityPlanning': '용량 계획',
  'breadcrumbs.documentList.root': '문서 처리',
  'breadcrumbs.documentList.documents': '문서',
  'breadcrumbs.documentList.ariaLabel': '이동 경로',
  'breadcrumbs.uploadDocument.root': '문서 처리',
  'breadcrumbs.uploadDocument.documents': '문서',
  'breadcrumbs.uploadDocument.upload': '문서 업로드',
  'breadcrumbs.uploadDocument.ariaLabel': '이동 경로',
};

/** The breadcrumb landmark at `entry`, found by its Korean name. */
const navAt = (entry: string): HTMLElement => {
  render(
    <IntlProvider locale="ko" defaultLocale="en" messages={KO}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/features/*" element={<Breadcrumbs />} />
          <Route path="/documents/query/*" element={<Breadcrumbs />} />
          <Route path="/documents/*" element={<Breadcrumbs />} />
        </Routes>
      </MemoryRouter>
    </IntlProvider>,
  );
  return screen.getByRole('navigation', { name: '이동 경로' });
};

// Cloudscape renders the list twice (the second copy is hidden and used to measure
// overflow) and adds a responsive "..." item; read the first list's crumbs only.
const firstList = (nav: HTMLElement): Element => nav.querySelector('ol') ?? nav;

const crumbsOf = (nav: HTMLElement): string[] =>
  Array.from(firstList(nav).querySelectorAll(':scope > li'))
    .map((li) => li.textContent?.trim() ?? '')
    .filter((text) => text !== '' && text !== '...');

const hrefsOf = (nav: HTMLElement): (string | null)[] =>
  Array.from(firstList(nav).querySelectorAll(':scope > li a[href]')).map((a) => a.getAttribute('href'));

describe('the layout breadcrumbs under ko', () => {
  it('names a page after the document list in Korean', () => {
    const crumbs = crumbsOf(navAt('/documents/capacity-planning'));

    expect(crumbs[0]).toBe('문서 처리');
    expect(crumbs[crumbs.length - 1]).toBe('용량 계획');
  });

  it('names the Extensions catalog in Korean', () => {
    expect(crumbsOf(navAt('/features'))).toEqual(['문서 처리', '확장 기능']);
  });

  it('reads an area module’s own trail in Korean, at the same hrefs as under en', () => {
    const nav = navAt('/documents/upload');
    const crumbs = crumbsOf(nav);

    expect(crumbs).toEqual(['문서 처리', '문서', '문서 업로드']);
    expect(hrefsOf(nav)).toEqual([`#${DEFAULT_PATH}`, `#${DOCUMENTS_PATH}`]);
    expect(screen.queryByRole('navigation', { name: 'Breadcrumbs' })).toBeNull();
  });
});
