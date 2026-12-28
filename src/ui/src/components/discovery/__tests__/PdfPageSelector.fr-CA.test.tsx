// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The page range selector of multi-section discovery under `fr-CA` with a marked catalog: the
 * heading, help text, range rows, buttons and the preview error come from the catalog. In
 * English the page counts read right at 1 and at 2 pages.
 */

import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

const { getDocument } = vi.hoisted(() => ({ getDocument: vi.fn() }));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('pdfjs-dist', () => ({ GlobalWorkerOptions: {}, getDocument }));

import PdfPageSelector from '../PdfPageSelector';

const pdf = (numPages: number) => ({
  promise: Promise.resolve({
    numPages,
    getPage: async () => ({
      getViewport: () => ({ width: 100, height: 140 }),
      render: () => ({ promise: Promise.resolve() }),
      cleanup: () => undefined,
    }),
  }),
});

beforeEach(() => {
  getDocument.mockReset();
  getDocument.mockImplementation(() => pdf(3));
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({} as unknown as CanvasRenderingContext2D);
  vi.spyOn(HTMLCanvasElement.prototype, 'toDataURL').mockReturnValue('data:image/jpeg;base64,AA==');
});

afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FILE = new File(['%PDF-1.4'], 'package.pdf', { type: 'application/pdf' });
const RANGES = [
  { start: 1, end: 2, label: 'Invoice' },
  { start: 3, end: 3 },
];
const FIXTURE_DATA = [
  // The document type the user typed in the first range.
  'Invoice',
  // A thumbnail's alternative text is data-free; the text of a failed preview is the reader's own message.
  'boom',
];

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

describe('PdfPageSelector under fr-CA', () => {
  it('shows only catalog text for the preview, the help, the range rows and the buttons', async () => {
    const { container } = renderWithIntl(
      <PdfPageSelector file={FILE} pageRanges={RANGES} onPageRangesChange={() => undefined} onAutoDetect={() => undefined} />,
      FR_CA,
    );
    await screen.findByText(/Document Preview/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA, attributes: ['aria-label', 'alt'] })).toEqual([]);
    expect(container.textContent).toContain('⟦📄 Document Preview (⟧3⟦ pages⟧⟦)⟧');
    expect(container.textContent).toContain('⟦Add page range⟧');
    expect(container.textContent).toContain('⟦✨ Auto-detect sections⟧');
    expect(container.innerHTML).toContain('alt="⟦Page ⟧1"');
    expect(container.innerHTML).toContain('aria-label="⟦Remove range ⟧1"');
  });

  it('shows catalog text while the pages load and when the preview fails', async () => {
    getDocument.mockImplementation(() => ({ promise: new Promise(() => undefined) }));
    const loading = renderWithIntl(<PdfPageSelector file={FILE} pageRanges={[]} onPageRangesChange={() => undefined} />, FR_CA);
    await screen.findByText(/⟦Loading PDF pages...⟧/);
    expect(textOutsideCatalog(loading.container, { allowed: FIXTURE_DATA })).toEqual([]);
    loading.unmount();

    getDocument.mockImplementation(() => ({ promise: Promise.reject(new Error('boom')) }));
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const failed = renderWithIntl(<PdfPageSelector file={FILE} pageRanges={[]} onPageRangesChange={() => undefined} />, FR_CA);
    await screen.findByText(/boom/);
    expect(failed.container.textContent).toContain('⟦Failed to load PDF preview: ⟧boom');
    expect(textOutsideCatalog(failed.container, { allowed: FIXTURE_DATA })).toEqual([]);
  });
});

describe('the preview error of PdfPageSelector', () => {
  const failWith = (reason: unknown) => {
    getDocument.mockImplementation(() => ({ promise: Promise.reject(reason) }));
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
  };
  const selector = <PdfPageSelector file={FILE} pageRanges={[]} onPageRangesChange={() => undefined} />;
  const english = () =>
    render(
      <IntlProvider locale="en" defaultLocale="en">
        {selector}
      </IntlProvider>,
    );

  it('shows the line when the error has no message, as before', async () => {
    failWith(new Error(''));
    const { container } = english();
    await waitFor(() => expect(container.textContent).toContain('Failed to load PDF preview:'));
  });

  it('reads the reason through getErrorMessage: a coded server text and a rejection that is not an Error', async () => {
    const WITH_CODE = {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: { ...markedCatalog(), 'common.apiError.code.staleEdit': 'Modification périmée : {detail}' },
    } as const;
    failWith(new Error('STALE_EDIT: pdf detail'));
    const coded = renderWithIntl(selector, WITH_CODE);
    await screen.findByText(/Modification périmée : pdf detail/);
    expect(coded.container.textContent).not.toContain('STALE_EDIT');
    coded.unmount();

    failWith({ message: 'plain reason' });
    const plain = renderWithIntl(selector, FR_CA);
    await screen.findByText(/plain reason/);
    expect(plain.container.textContent).toContain('⟦Failed to load PDF preview: ⟧plain reason');
    expect(plain.container.textContent).not.toContain('undefined');
  });

  it('rewords the line when the language is switched', async () => {
    const WITH_CODE = {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: { ...markedCatalog(), 'common.apiError.code.staleEdit': 'Modification périmée : {detail}' },
    } as const;
    failWith(new Error('STALE_EDIT: pdf detail'));
    const view = renderWithIntl(selector, WITH_CODE);
    await screen.findByText(/Modification périmée : pdf detail/);
    view.setLocale('en');
    await screen.findByText('Failed to load PDF preview: STALE_EDIT: pdf detail');
  });
});

describe('PdfPageSelector in English', () => {
  const english = () =>
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <PdfPageSelector file={FILE} pageRanges={RANGES} onPageRangesChange={() => undefined} />
      </IntlProvider>,
    );

  it('words the page counts at 1 and 2 pages', async () => {
    const { container } = english();
    await screen.findByText(/Document Preview/);
    expect(container.textContent).toContain('📄 Document Preview (3 pages)');
    expect(container.textContent).toContain('(2 pages)');
    expect(container.textContent).toContain('(1 page)');
    expect(container.textContent).toContain('Range 1:');
    expect(container.textContent).toContain('Pages');
    expect(container.textContent).toContain('to');
  });

  it('words a one-page document without the plural', async () => {
    getDocument.mockImplementation(() => pdf(1));
    const { container } = english();
    await screen.findByText(/Document Preview/);
    expect(container.textContent).toContain('📄 Document Preview (1 page)');
  });
});
