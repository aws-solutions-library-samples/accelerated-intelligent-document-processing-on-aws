// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * What the page-image viewer shows when a previous version's page image is gone.
 *
 * While a past run of a document is selected, the viewer signs each page image at
 * the object version that run's manifest pins. The PII Anonymization extension's
 * tokenize-and-restore mode deletes every earlier version of a page image it
 * rewrites, so that no untokenized original survives; a reprocess of a tokenized
 * document therefore removes the versions earlier runs pin (issue #2869). The
 * signing still succeeds (it does not check that the version exists), and the
 * image fetch is what fails. The viewer then says that the previous version's page
 * image was removed, in English and French (Canada), instead of drawing its
 * generic "Image load error" picture, which it keeps for the current version.
 */

import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const { mockGraphql, versionContext } = vi.hoisted(() => ({
  mockGraphql: vi.fn(),
  versionContext: {
    current: {
      isHistorical: false,
      runId: null as string | null,
      versionIdForUri: (_uri?: string | null): string | undefined => undefined,
    },
  },
}));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: mockGraphql }) }));
vi.mock('../../../graphql/generated', () => ({ getFilePresignedUrls: 'query GetFilePresignedUrls' }));
vi.mock('../../../contexts/document-version', () => ({ useDocumentVersion: () => versionContext.current }));

import PageImageViewer from '../PageImageViewer';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));
const REMOVED_ID = 'documents.pageImage.earlierRunImageRemoved';
const REMOVED_EN = /The page image of this previous version is no longer available/;

const PAGES = [{ Id: '1', ImageUri: 's3://out/doc/pages/1/image.jpg' }];

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

// Stable objects on purpose: the viewer's signing effect does not depend on the
// context, but a new function per render would make the test's intent less clear.
const HISTORICAL = { isHistorical: true, runId: 'run-1', versionIdForUri: () => 'v-pinned' };
const CURRENT = { isHistorical: false, runId: null, versionIdForUri: () => undefined };

beforeEach(() => {
  mockGraphql.mockReset().mockImplementation(async (args: { variables: { files: Array<{ s3Uri: string }> } }) => ({
    data: {
      getFilePresignedUrls: {
        results: args.variables.files.map((f) => ({
          s3Uri: f.s3Uri,
          presignedUrl: 'https://signed.example/p1',
          contentType: 'image/jpeg',
        })),
      },
    },
  }));
});

describe('PageImageViewer, a previous version whose page image is gone', () => {
  it('says the previous version page image was removed when its pinned version cannot be loaded', async () => {
    versionContext.current = HISTORICAL;
    render(<PageImageViewer pageIds={['1']} documentPages={PAGES} />, { wrapper: English });

    const image = await screen.findByAltText('Page 1');
    fireEvent.error(image);

    expect(await screen.findByText(REMOVED_EN)).toBeDefined();
    expect(screen.getByText(/tokenized again/)).toBeDefined();
    expect(screen.queryByAltText('Page 1')).toBeNull();
    // The version was requested pinned, so this is about that version.
    expect(mockGraphql.mock.calls[0][0].variables.files).toEqual([{ s3Uri: PAGES[0].ImageUri, versionId: 'v-pinned' }]);
  });

  it('keeps the generic fallback image for the current version', async () => {
    versionContext.current = CURRENT;
    render(<PageImageViewer pageIds={['1']} documentPages={PAGES} />, { wrapper: English });

    const image = await screen.findByAltText('Page 1');
    fireEvent.error(image);

    await waitFor(() => expect(image.getAttribute('src')).toMatch(/^data:image\/svg\+xml/));
    expect(screen.queryByText(REMOVED_EN)).toBeNull();
  });

  it('says it in French (Canada)', async () => {
    versionContext.current = HISTORICAL;
    expect(FR[REMOVED_ID]).toBeTruthy();
    renderWithIntl(<PageImageViewer pageIds={['1']} documentPages={PAGES} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: FR,
    });

    const image = await screen.findByRole('img');
    fireEvent.error(image);

    // Matched on the shipped text with whitespace collapsed: the catalog writes the
    // no-break spaces Canadian typography puts inside guillemets.
    const shipped = FR[REMOVED_ID].replace(/\s+/g, ' ');
    expect(
      await screen.findByText(
        (_, node) => node?.textContent?.replace(/\s+/g, ' ') === shipped && node.tagName !== 'BODY' && node.childElementCount === 0,
      ),
    ).toBeDefined();
    expect(screen.queryByText(REMOVED_EN)).toBeNull();
  });
});
