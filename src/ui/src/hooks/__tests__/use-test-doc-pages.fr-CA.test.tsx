// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The test document preview's error under `fr-CA`: the sentence and the hook's own reasons come
 * from the catalog, a reason the browser or PDF reader gave and S3's status text stay as they
 * came, and the error follows a language switch because the hook keeps what happened and words
 * it while it renders. The edit screen shows this string in an Alert as it is.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { renderHookWithIntl } from '../../test-utils/renderWithIntl';
import { markedCatalog } from '../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
const graphql = vi.hoisted(() => vi.fn());
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('pdfjs-dist', () => ({ GlobalWorkerOptions: {}, getDocument: vi.fn() }));

import useTestDocPages from '../use-test-doc-pages';

const fr = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

beforeEach(() => {
  graphql.mockReset();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

describe('useTestDocPages errors', () => {
  it('words a missing download link from the catalog, and follows a language switch', async () => {
    graphql.mockResolvedValue({ data: { getFilePresignedUrl: { presignedUrl: null } } });
    const view = renderHookWithIntl(() => useTestDocPages('bucket', 'set/input/a.pdf'), fr);
    await waitFor(() => expect(view.result.current.error).toBe('⟦Failed to load document preview: ⟧⟦No presigned URL returned by server⟧'));
    expect(view.result.current).toEqual(expect.objectContaining({ pages: [], isLoading: false, previewUnavailable: false }));

    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to load document preview: No presigned URL returned by server'));
  });

  it("words a failed S3 download from the catalog and keeps S3's status as sent", async () => {
    graphql.mockResolvedValue({ data: { getFilePresignedUrl: { presignedUrl: 'https://example.com/a.pdf' } } });
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 403, statusText: 'Forbidden' }));
    const view = renderHookWithIntl(() => useTestDocPages('bucket', 'set/input/a.pdf'), fr);
    await waitFor(() => expect(view.result.current.error).toBe('⟦Failed to load document preview: ⟧⟦S3 fetch failed: ⟧403⟦ ⟧Forbidden'));
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to load document preview: S3 fetch failed: 403 Forbidden'));
  });

  it('keeps any other reason as it came, inside the catalog sentence', async () => {
    graphql.mockRejectedValue(new Error('Network error'));
    const view = renderHookWithIntl(() => useTestDocPages('bucket', 'set/input/a.png'), fr);
    await waitFor(() => expect(view.result.current.error).toBe('⟦Failed to load document preview: ⟧Network error'));
  });
});
