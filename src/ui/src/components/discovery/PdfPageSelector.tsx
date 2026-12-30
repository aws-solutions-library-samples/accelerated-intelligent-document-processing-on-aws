// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/* eslint-disable react/no-array-index-key */

/**
 * PdfPageSelector — renders page thumbnails from a local PDF file and lets
 * the user define page ranges for multi-section discovery.
 *
 * Uses pdfjs-dist (Mozilla PDF.js) to render thumbnails entirely in the browser
 * from the local File object — no backend round-trip needed for the preview.
 */

import React, { useState, useEffect, useCallback } from 'react';
import { colorBackgroundCellShaded, colorBorderDividerDefault } from '@cloudscape-design/design-tokens';
import { Box, Button, SpaceBetween, Input, StatusIndicator } from '@cloudscape-design/components';
import { FormattedMessage, defineMessages, useIntl, type NoMessageValues } from 'react-intl';

import { getErrorMessage } from '../../utils/errorUtils';

// Color palette for page range highlighting. Hardcoded on purpose: each range needs an
// identity colour with a translucent fill of the same hue, and no design token has that role.
const RANGE_COLORS = [
  'rgba(0, 115, 187, 0.25)', // blue
  'rgba(21, 132, 67, 0.25)', // green
  'rgba(232, 114, 0, 0.25)', // orange
  'rgba(148, 64, 196, 0.25)', // purple
  'rgba(201, 37, 45, 0.25)', // red
  'rgba(0, 168, 168, 0.25)', // teal
];

const RANGE_BORDER_COLORS = ['#0073bb', '#158443', '#e87200', '#9440c4', '#c9252d', '#00a8a8'];

// The 2D drawing context of the off-screen canvas the thumbnails are rendered on; not text shown.
const CANVAS_CONTEXT = '2d';

const messages = defineMessages<{
  loadFailed: { readonly message: string };
  loading: NoMessageValues;
  previewHeading: { readonly count: number };
  previewHelp: NoMessageValues;
  pageAlt: { readonly number: number };
  rangeLabel: { readonly number: number };
  pages: NoMessageValues;
  to: NoMessageValues;
  rangeSize: { readonly count: number };
  labelPlaceholder: NoMessageValues;
  removeRange: { readonly number: number };
  addRange: NoMessageValues;
  autoDetect: NoMessageValues;
}>({
  loadFailed: {
    id: 'discovery.pdfPageSelector.loadFailed',
    defaultMessage: 'Failed to load PDF preview: {message}',
    description:
      'Error shown in place of the page thumbnails of the PDF chosen for multi-section discovery when the PDF cannot be read. {message} is the reason the PDF reader gave, shown as it is.',
  },
  loading: {
    id: 'discovery.pdfPageSelector.loading',
    defaultMessage: 'Loading PDF pages...',
    description: 'Loading indicator shown while the page thumbnails of the PDF chosen for multi-section discovery are drawn.',
  },
  previewHeading: {
    id: 'discovery.pdfPageSelector.previewHeading',
    defaultMessage: '📄 Document Preview ({count, plural, one {# page} other {# pages}})',
    description:
      'Heading above the page thumbnails of the PDF chosen for multi-section discovery, which starts with a page emoji. {count} is the number of pages of the PDF.',
  },
  previewHelp: {
    id: 'discovery.pdfPageSelector.previewHelp',
    defaultMessage:
      'Define page ranges below to discover multiple classes from different sections of this document. Each range will create a separate discovery job.',
    description: 'Help text under the heading of the page thumbnails of the PDF chosen for multi-section discovery.',
  },
  pageAlt: {
    id: 'discovery.pdfPageSelector.pageAlt',
    defaultMessage: 'Page {number}',
    description:
      'Alternative text of one page thumbnail of the PDF chosen for multi-section discovery. {number} is the page number, starting at 1.',
  },
  rangeLabel: {
    id: 'discovery.pdfPageSelector.rangeLabel',
    defaultMessage: 'Range {number}:',
    description:
      'Label at the start of one page-range row of the multi-section discovery form. {number} is the position of the range, starting at 1.',
  },
  pages: {
    id: 'discovery.pdfPageSelector.pages',
    defaultMessage: 'Pages',
    description: 'Word before the first-page field of a page-range row: the range runs over "Pages 3 to 5".',
  },
  to: {
    id: 'discovery.pdfPageSelector.to',
    defaultMessage: 'to',
    description: 'Word between the first-page field and the last-page field of a page-range row: the range runs over "Pages 3 to 5".',
  },
  rangeSize: {
    id: 'discovery.pdfPageSelector.rangeSize',
    defaultMessage: '({count, plural, one {# page} other {# pages}})',
    description: 'Size of one page range, in parentheses after its last-page field. {count} is the number of pages the range covers.',
  },
  labelPlaceholder: {
    id: 'discovery.pdfPageSelector.labelPlaceholder',
    defaultMessage: 'Document type (optional)',
    description: 'Placeholder of the field where the user names the type of document found in a page range.',
  },
  removeRange: {
    id: 'discovery.pdfPageSelector.removeRange',
    defaultMessage: 'Remove range {number}',
    description: 'Accessible name of the button that removes one page range. {number} is the position of the range, starting at 1.',
  },
  addRange: {
    id: 'discovery.pdfPageSelector.addRange',
    defaultMessage: 'Add page range',
    description: 'Button that adds a page range to the multi-section discovery form.',
  },
  autoDetect: {
    id: 'discovery.pdfPageSelector.autoDetect',
    defaultMessage: '✨ Auto-detect sections',
    description: 'Button that asks the model to find the sections of the PDF and fill the page ranges. Starts with a sparkles emoji.',
  },
});

export interface PageRange {
  start: number;
  end: number;
  label?: string;
}

interface PdfPageSelectorProps {
  file: File | null;
  pageRanges: PageRange[];
  onPageRangesChange: (ranges: PageRange[]) => void;
  disabled?: boolean;
  onAutoDetect?: () => void;
  isAutoDetecting?: boolean;
}

/** Validate a single range string like "3-5" */
const isValidRangeInput = (value: string): boolean => {
  return /^\d+$/.test(value.trim());
};

const PdfPageSelector: React.FC<PdfPageSelectorProps> = ({
  file,
  pageRanges,
  onPageRangesChange,
  disabled = false,
  onAutoDetect,
  isAutoDetecting = false,
}) => {
  const intl = useIntl();
  const [thumbnails, setThumbnails] = useState<string[]>([]);
  const [numPages, setNumPages] = useState(0);
  const [isLoading, setIsLoading] = useState(false);
  const [loadError, setLoadError] = useState<{ cause: unknown } | null>(null);

  // Load PDF and render thumbnails when file changes
  useEffect(() => {
    if (!file || !file.name.toLowerCase().endsWith('.pdf')) {
      setThumbnails([]);
      setNumPages(0);
      setLoadError(null);
      return;
    }

    let cancelled = false;

    const renderThumbnails = async () => {
      setIsLoading(true);
      setLoadError(null);
      setThumbnails([]);

      try {
        // Dynamic import for code splitting — pdfjs-dist is ~2MB
        const pdfjsLib = await import('pdfjs-dist');

        // Set worker source (uses bundled worker)
        pdfjsLib.GlobalWorkerOptions.workerSrc = new URL('pdfjs-dist/build/pdf.worker.mjs', import.meta.url).toString();

        // Read file as ArrayBuffer
        const arrayBuffer = await file.arrayBuffer();
        if (cancelled) return;

        // Load PDF document
        const pdf = await pdfjsLib.getDocument({ data: arrayBuffer, isEvalSupported: false }).promise;
        if (cancelled) return;

        const totalPages = pdf.numPages;
        setNumPages(totalPages);

        // Render each page as a small thumbnail
        const thumbs: string[] = [];
        const THUMB_WIDTH = 120;

        for (let i = 1; i <= totalPages; i++) {
          if (cancelled) break;

          const page = await pdf.getPage(i);
          const viewport = page.getViewport({ scale: 1 });
          const scale = THUMB_WIDTH / viewport.width;
          const scaledViewport = page.getViewport({ scale });

          // Create an off-screen canvas for rendering
          const canvas = document.createElement('canvas');
          canvas.width = scaledViewport.width;
          canvas.height = scaledViewport.height;
          const ctx = canvas.getContext(CANVAS_CONTEXT);

          if (ctx) {
            await page.render({
              canvasContext: ctx,
              viewport: scaledViewport,
            }).promise;
            thumbs.push(canvas.toDataURL('image/jpeg', 0.7));
          }

          page.cleanup();
        }

        if (!cancelled) {
          setThumbnails(thumbs);
        }
      } catch (err) {
        if (!cancelled) {
          console.error('Error rendering PDF thumbnails:', err);
          setLoadError({ cause: err });
        }
      } finally {
        if (!cancelled) {
          setIsLoading(false);
        }
      }
    };

    renderThumbnails();

    return () => {
      cancelled = true;
    };
  }, [file]);

  /** Determine which color index a page belongs to (or -1 if no range) */
  const getPageRangeIndex = useCallback(
    (pageNum: number): number => {
      for (let i = 0; i < pageRanges.length; i++) {
        if (pageNum >= pageRanges[i].start && pageNum <= pageRanges[i].end) {
          return i;
        }
      }
      return -1;
    },
    [pageRanges],
  );

  const addRange = () => {
    // Default: next unassigned page or page 1
    const lastEnd = pageRanges.length > 0 ? pageRanges[pageRanges.length - 1].end : 0;
    const newStart = Math.min(lastEnd + 1, numPages);
    const newEnd = numPages;
    onPageRangesChange([...pageRanges, { start: newStart, end: newEnd }]);
  };

  const removeRange = (index: number) => {
    const updated = [...pageRanges];
    updated.splice(index, 1);
    onPageRangesChange(updated);
  };

  const updateRange = (index: number, field: 'start' | 'end', value: string) => {
    if (!isValidRangeInput(value) && value !== '') return;
    const num = parseInt(value, 10);
    if (value !== '' && (isNaN(num) || num < 1 || num > numPages)) return;

    const updated = [...pageRanges];
    if (value === '') {
      updated[index] = { ...updated[index], [field]: field === 'start' ? 1 : numPages };
    } else {
      updated[index] = { ...updated[index], [field]: num };
    }
    onPageRangesChange(updated);
  };

  // Don't render if no PDF is selected
  if (!file || !file.name.toLowerCase().endsWith('.pdf')) {
    return null;
  }

  return (
    <Box padding={{ top: 's' }}>
      {/* Thumbnail grid */}
      {isLoading && (
        <Box padding="s">
          <StatusIndicator type="loading">
            <FormattedMessage {...messages.loading} />
          </StatusIndicator>
        </Box>
      )}

      {loadError && (
        <Box padding="s">
          <StatusIndicator type="error">
            {intl.formatMessage(messages.loadFailed, { message: getErrorMessage(loadError.cause, intl) })}
          </StatusIndicator>
        </Box>
      )}

      {thumbnails.length > 0 && (
        <Box>
          <Box variant="h4" margin={{ bottom: 'xs' }}>
            <FormattedMessage {...messages.previewHeading} values={{ count: numPages }} />
          </Box>
          <Box fontSize="body-s" color="text-body-secondary" margin={{ bottom: 's' }}>
            <FormattedMessage {...messages.previewHelp} />
          </Box>

          {/* Thumbnail strip */}
          <div
            style={{
              display: 'flex',
              flexWrap: 'wrap',
              gap: '8px',
              marginBottom: '16px',
              padding: '8px',
              backgroundColor: colorBackgroundCellShaded,
              borderRadius: '8px',
              border: `1px solid ${colorBorderDividerDefault}`,
            }}
          >
            {thumbnails.map((thumb, idx) => {
              const pageNum = idx + 1;
              const rangeIdx = getPageRangeIndex(pageNum);
              const bgColor = rangeIdx >= 0 ? RANGE_COLORS[rangeIdx % RANGE_COLORS.length] : 'transparent';
              const borderColor = rangeIdx >= 0 ? RANGE_BORDER_COLORS[rangeIdx % RANGE_BORDER_COLORS.length] : colorBorderDividerDefault;

              return (
                <div
                  key={`thumb-${pageNum}`}
                  style={{
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    padding: '4px',
                    borderRadius: '6px',
                    border: `2px solid ${borderColor}`,
                    backgroundColor: bgColor,
                    transition: 'all 0.2s ease',
                    cursor: 'default',
                  }}
                >
                  <img
                    src={thumb}
                    alt={intl.formatMessage(messages.pageAlt, { number: pageNum })}
                    style={{
                      width: '80px',
                      height: 'auto',
                      borderRadius: '2px',
                      boxShadow: '0 1px 3px rgba(0,0,0,0.12)',
                    }}
                  />
                  <Box fontSize="body-s" fontWeight={rangeIdx >= 0 ? 'bold' : 'normal'} margin={{ top: 'xxs' }}>
                    {pageNum}
                  </Box>
                </div>
              );
            })}
          </div>

          {/* Page range inputs */}
          <SpaceBetween size="xs">
            {pageRanges.map((range, idx) => (
              <div
                key={`range-${range.start}-${range.end}-${idx}`}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: '8px',
                  padding: '6px 10px',
                  borderRadius: '6px',
                  borderLeft: `4px solid ${RANGE_BORDER_COLORS[idx % RANGE_BORDER_COLORS.length]}`,
                  backgroundColor: RANGE_COLORS[idx % RANGE_COLORS.length],
                }}
              >
                <div style={{ minWidth: '70px' }}>
                  <Box fontSize="body-s" fontWeight="bold" color="text-body-secondary">
                    <FormattedMessage {...messages.rangeLabel} values={{ number: idx + 1 }} />
                  </Box>
                </div>
                <Box fontSize="body-s">
                  <FormattedMessage {...messages.pages} />
                </Box>
                <div style={{ width: '70px' }}>
                  <Input
                    value={String(range.start)}
                    onChange={({ detail }) => updateRange(idx, 'start', detail.value)}
                    type="number"
                    disabled={disabled}
                    inputMode="numeric"
                  />
                </div>
                <Box fontSize="body-s">
                  <FormattedMessage {...messages.to} />
                </Box>
                <div style={{ width: '70px' }}>
                  <Input
                    value={String(range.end)}
                    onChange={({ detail }) => updateRange(idx, 'end', detail.value)}
                    type="number"
                    disabled={disabled}
                    inputMode="numeric"
                  />
                </div>
                <Box fontSize="body-s" color="text-body-secondary">
                  <FormattedMessage {...messages.rangeSize} values={{ count: range.end - range.start + 1 }} />
                </Box>
                <div style={{ flex: 1, minWidth: '120px' }}>
                  <Input
                    value={range.label || ''}
                    onChange={({ detail }) => {
                      const updated = [...pageRanges];
                      updated[idx] = { ...updated[idx], label: detail.value };
                      onPageRangesChange(updated);
                    }}
                    placeholder={intl.formatMessage(messages.labelPlaceholder)}
                    disabled={disabled}
                  />
                </div>
                <Button
                  iconName="close"
                  variant="icon"
                  onClick={() => removeRange(idx)}
                  disabled={disabled}
                  ariaLabel={intl.formatMessage(messages.removeRange, { number: idx + 1 })}
                />
              </div>
            ))}

            <SpaceBetween size="xs" direction="horizontal">
              <Button iconName="add-plus" onClick={addRange} disabled={disabled || isAutoDetecting || numPages === 0} variant="link">
                <FormattedMessage {...messages.addRange} />
              </Button>
              {onAutoDetect && (
                <Button
                  onClick={onAutoDetect}
                  loading={isAutoDetecting}
                  disabled={disabled || isAutoDetecting || numPages === 0}
                  variant="link"
                >
                  <FormattedMessage {...messages.autoDetect} />
                </Button>
              )}
            </SpaceBetween>
          </SpaceBetween>
        </Box>
      )}
    </Box>
  );
};

export default PdfPageSelector;
