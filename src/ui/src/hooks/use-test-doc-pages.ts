// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * useTestDocPages — client-side page images for a test set document.
 *
 * Test set documents have never been processed, so no page images exist in
 * S3 (unlike processed documents, whose pages/<n>/image.jpg the pipeline
 * writes). Instead we fetch the source bytes via a server-issued presigned
 * URL (getFilePresignedUrl — its bucket allow-list covers the TestSetBucket,
 * unlike the Cognito identity-pool role used for client-side signing) and
 * render pages in the browser:
 *   - PDFs: pdfjs-dist render-to-canvas -> blob URLs (one per page)
 *   - png/jpg/jpeg/gif/webp: single page, the presigned URL as-is
 *   - TIFF: browsers cannot decode TIFF; pages come back empty with a flag
 *     so the caller can show a placeholder (GT editing still works).
 */

import { useState, useEffect } from 'react';
import { defineMessages, useIntl, type IntlShape, type NoMessageValues } from 'react-intl';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../api/client-shim';
import { getFilePresignedUrl } from '../graphql/generated';
import { getErrorMessage } from '../utils/errorUtils';

const client = generateClient();
const logger = new ConsoleLogger('useTestDocPages');

// Render width for PDF pages — large enough to read field values when zoomed.
const PDF_RENDER_WIDTH = 1200;
/** The canvas rendering context the pages draw into. */
const CANVAS_CONTEXT_TYPE = '2d';

const messages = defineMessages<{
  loadFailed: { readonly error: string };
  noPresignedUrl: NoMessageValues;
  fetchFailed: { readonly status: number; readonly statusText: string };
}>({
  loadFailed: {
    id: 'testStudio.testDocPages.loadFailed',
    defaultMessage: 'Failed to load document preview: {error}',
    description:
      "Error above a test set document's page images on its ground truth edit screen, when the pages could not be loaded. {error} is the reason: one of the other messages here, or the text the browser or PDF reader gave.",
  },
  noPresignedUrl: {
    id: 'testStudio.testDocPages.noPresignedUrl',
    defaultMessage: 'No presigned URL returned by server',
    description:
      'The reason in "Failed to load document preview: {error}" when the server returned no download link for the document. "Presigned URL" is the S3 term for a time-limited download link.',
  },
  fetchFailed: {
    id: 'testStudio.testDocPages.fetchFailed',
    defaultMessage: 'S3 fetch failed: {status} {statusText}',
    description:
      'The reason in "Failed to load document preview: {error}" when downloading the document from S3 failed. {status} is the HTTP status code and {statusText} its text, as S3 sent them (for example 403 Forbidden).',
  },
});

/**
 * Why the pages could not be loaded, kept as data and worded while the hook renders, so the error
 * follows the current language: the load runs in an effect that may start before the catalog arrives.
 * `cause` is what the browser or the PDF reader threw, worded by `getErrorMessage` (its own text, as it came).
 */
type PagesFailure =
  | { kind: 'noPresignedUrl' }
  | { kind: 'fetchFailed'; status: number; statusText: string }
  | { kind: 'other'; cause: unknown };

class PagesFailureError extends Error {
  constructor(readonly failure: PagesFailure) {
    super(failure.kind);
  }
}

const formatFailure = (intl: IntlShape, failure: PagesFailure): string => {
  let error: string;
  if (failure.kind === 'noPresignedUrl') error = intl.formatMessage(messages.noPresignedUrl);
  else if (failure.kind === 'fetchFailed')
    error = intl.formatMessage(messages.fetchFailed, { status: failure.status, statusText: failure.statusText });
  else error = getErrorMessage(failure.cause, intl);
  return intl.formatMessage(messages.loadFailed, { error });
};

export interface TestDocPage {
  Id: string;
  ImageUri: string; // blob:/https: URL consumable by PageImageViewer as-is
}

interface UseTestDocPagesResult {
  pages: TestDocPage[];
  isLoading: boolean;
  error: string | null;
  /** True when the source format has no in-browser preview (TIFF). */
  previewUnavailable: boolean;
}

const IMAGE_EXTENSIONS = ['png', 'jpg', 'jpeg', 'gif', 'webp'];
const TIFF_EXTENSIONS = ['tif', 'tiff'];

const useTestDocPages = (bucket: string | undefined, inputKey: string | undefined): UseTestDocPagesResult => {
  const [pages, setPages] = useState<TestDocPage[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const intl = useIntl();
  const [failure, setFailure] = useState<PagesFailure | null>(null);
  const error = failure ? formatFailure(intl, failure) : null;
  const [previewUnavailable, setPreviewUnavailable] = useState(false);

  useEffect(() => {
    if (!bucket || !inputKey) {
      setPages([]);
      return undefined;
    }

    let cancelled = false;
    const blobUrls: string[] = [];

    const load = async () => {
      setIsLoading(true);
      setFailure(null);
      setPreviewUnavailable(false);
      setPages([]);

      try {
        const extension = inputKey.split('.').pop()?.toLowerCase() ?? '';

        if (TIFF_EXTENSIONS.includes(extension)) {
          setPreviewUnavailable(true);
          return;
        }

        const s3Uri = `s3://${bucket}/${inputKey}`;
        const response = await client.graphql({
          query: getFilePresignedUrl,
          variables: { s3Uri },
        });
        const presignedUrl = response.data?.getFilePresignedUrl?.presignedUrl;
        if (!presignedUrl) {
          throw new PagesFailureError({ kind: 'noPresignedUrl' });
        }
        if (cancelled) return;

        if (IMAGE_EXTENSIONS.includes(extension)) {
          setPages([{ Id: '1', ImageUri: presignedUrl }]);
          return;
        }

        // Treat everything else as PDF (test sets only allow pdf + image types).
        // Dynamic import for code splitting — pdfjs-dist is ~2MB.
        const pdfjsLib = await import('pdfjs-dist');
        pdfjsLib.GlobalWorkerOptions.workerSrc = new URL('pdfjs-dist/build/pdf.worker.mjs', import.meta.url).toString();

        const fileResponse = await fetch(presignedUrl);
        if (!fileResponse.ok) {
          throw new PagesFailureError({ kind: 'fetchFailed', status: fileResponse.status, statusText: fileResponse.statusText });
        }
        const arrayBuffer = await fileResponse.arrayBuffer();
        if (cancelled) return;

        const pdf = await pdfjsLib.getDocument({ data: arrayBuffer, isEvalSupported: false }).promise;
        if (cancelled) return;

        const rendered: TestDocPage[] = [];
        for (let i = 1; i <= pdf.numPages; i += 1) {
          if (cancelled) break;

          const page = await pdf.getPage(i);
          const viewport = page.getViewport({ scale: 1 });
          const scale = PDF_RENDER_WIDTH / viewport.width;
          const scaledViewport = page.getViewport({ scale });

          const canvas = document.createElement('canvas');
          canvas.width = scaledViewport.width;
          canvas.height = scaledViewport.height;
          const ctx = canvas.getContext(CANVAS_CONTEXT_TYPE);
          if (ctx) {
            await page.render({ canvasContext: ctx, viewport: scaledViewport }).promise;

            const blob = await new Promise<Blob | null>((resolve) => {
              canvas.toBlob(resolve, 'image/jpeg', 0.85);
            });
            if (blob) {
              const blobUrl = URL.createObjectURL(blob);
              blobUrls.push(blobUrl);
              rendered.push({ Id: String(i), ImageUri: blobUrl });
            }
          }
          page.cleanup();
        }

        if (!cancelled) {
          setPages(rendered);
        }
      } catch (err) {
        logger.error('Error rendering test document pages:', err);
        if (!cancelled) {
          setFailure(err instanceof PagesFailureError ? err.failure : { kind: 'other', cause: err });
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    };

    load();

    return () => {
      cancelled = true;
      blobUrls.forEach((url) => URL.revokeObjectURL(url));
    };
  }, [bucket, inputKey]);

  return { pages, isLoading, error, previewUnavailable };
};

export default useTestDocPages;
