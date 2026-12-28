// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useState } from 'react';
import {
  defineMessages,
  FormattedMessage,
  useIntl,
  type IntlShape,
  type MessageDescriptor,
  type MessageTag,
  type NoMessageValues,
} from 'react-intl';
import {
  Alert,
  Modal,
  Box,
  SpaceBetween,
  Button,
  Table,
  TextFilter,
  Pagination,
  Header,
  ButtonDropdown,
  Badge,
} from '@cloudscape-design/components';
import useLocaleCollection from '../../hooks/use-locale-collection';
import { formatDateTime, formatNumber, useFormatters } from '../../i18n/format';
import { compareByShownText } from '../../i18n/collate';
import type { Locale } from '../../i18n/locales';
import { statusLabel } from '../common/object-status-renderer';

interface DocumentItem {
  ObjectKey: string;
  InitialEventTime?: string;
  documentClass?: string;
  isMultiClass?: boolean;
  ObjectStatus?: string;
  metering?: Record<string, unknown>;
  [key: string]: unknown;
}

interface DateRange {
  startDateTime: string;
  endDateTime: string;
}

interface DocumentPickerModalProps {
  visible: boolean;
  onDismiss: () => void;
  recentDocuments: DocumentItem[];
  selectedDocuments: DocumentItem[];
  setSelectedDocuments: (items: DocumentItem[]) => void;
  onUseSelectedDocuments: () => void;
  onUseDocument: (doc: DocumentItem) => void;
  configuration?: Record<string, unknown> | null;
  periodsToLoad?: number;
  setPeriodsToLoad?: ((count: number) => void) | null;
  customDateRange?: DateRange | null;
  onCustomDateRange?: (() => void) | null;
  loading?: boolean;
  onRefresh?: (() => void) | null;
  /** Said above the table when the list offered is a sample rather than every document. */
  samplingNote?: string | null;
}

const periodMessages = defineMessages<{
  hrs2: NoMessageValues;
  hrs4: NoMessageValues;
  hrs8: NoMessageValues;
  day1: NoMessageValues;
  days2: NoMessageValues;
  week1: NoMessageValues;
  weeks2: NoMessageValues;
  days30: NoMessageValues;
  custom: NoMessageValues;
}>({
  hrs2: {
    id: 'capacityPlanning.documentPicker.period.hrs2',
    defaultMessage: '2 hrs',
    description:
      'Item of the "Load" time-period menu in the Select Documents dialog: documents from the last 2 hours. Short; "hrs" is an abbreviation of hours.',
  },
  hrs4: {
    id: 'capacityPlanning.documentPicker.period.hrs4',
    defaultMessage: '4 hrs',
    description:
      'Item of the "Load" time-period menu in the Select Documents dialog: the last 4 hours. Short; "hrs" is an abbreviation of hours.',
  },
  hrs8: {
    id: 'capacityPlanning.documentPicker.period.hrs8',
    defaultMessage: '8 hrs',
    description:
      'Item of the "Load" time-period menu in the Select Documents dialog: the last 8 hours. Short; "hrs" is an abbreviation of hours.',
  },
  day1: {
    id: 'capacityPlanning.documentPicker.period.day1',
    defaultMessage: '1 day',
    description:
      'Item of the "Load" time-period menu in the Select Documents dialog: the last day. Also the text shown on the menu button when no period matches.',
  },
  days2: {
    id: 'capacityPlanning.documentPicker.period.days2',
    defaultMessage: '2 days',
    description: 'Item of the "Load" time-period menu in the Select Documents dialog: the last 2 days.',
  },
  week1: {
    id: 'capacityPlanning.documentPicker.period.week1',
    defaultMessage: '1 week',
    description: 'Item of the "Load" time-period menu in the Select Documents dialog: the last week.',
  },
  weeks2: {
    id: 'capacityPlanning.documentPicker.period.weeks2',
    defaultMessage: '2 weeks',
    description: 'Item of the "Load" time-period menu in the Select Documents dialog: the last 2 weeks.',
  },
  days30: {
    id: 'capacityPlanning.documentPicker.period.days30',
    defaultMessage: '30 days',
    description: 'Item of the "Load" time-period menu in the Select Documents dialog: the last 30 days.',
  },
  custom: {
    id: 'capacityPlanning.documentPicker.period.custom',
    defaultMessage: 'Custom range...',
    description: 'Item of the "Load" time-period menu in the Select Documents dialog. Opens a dialog to choose a start and an end date.',
  },
});

// Time period configuration (matching main Document List)
const DOCUMENT_LIST_SHARDS_PER_DAY = 6;
const TIME_PERIOD_DROPDOWN_CONFIG: Record<string, { count: number; text: MessageDescriptor }> = {
  'refresh-2h': { count: 0.5, text: periodMessages.hrs2 },
  'refresh-4h': { count: 1, text: periodMessages.hrs4 },
  'refresh-8h': { count: DOCUMENT_LIST_SHARDS_PER_DAY / 3, text: periodMessages.hrs8 },
  'refresh-1d': { count: DOCUMENT_LIST_SHARDS_PER_DAY, text: periodMessages.day1 },
  'refresh-2d': { count: 2 * DOCUMENT_LIST_SHARDS_PER_DAY, text: periodMessages.days2 },
  'refresh-1w': { count: 7 * DOCUMENT_LIST_SHARDS_PER_DAY, text: periodMessages.week1 },
  'refresh-2w': { count: 14 * DOCUMENT_LIST_SHARDS_PER_DAY, text: periodMessages.weeks2 },
  'refresh-1m': { count: 30 * DOCUMENT_LIST_SHARDS_PER_DAY, text: periodMessages.days30 },
  'custom-range': { count: -1, text: periodMessages.custom },
};
const TIME_PERIOD_DROPDOWN_KEYS = Object.keys(TIME_PERIOD_DROPDOWN_CONFIG);

const columnMessages = defineMessages<{
  documentId: NoMessageValues;
  submitted: NoMessageValues;
  documentClass: NoMessageValues;
  multiSection: NoMessageValues;
  status: NoMessageValues;
  pages: NoMessageValues;
  tokenUsage: NoMessageValues;
  ocr: { tokens: string; strong: MessageTag };
  classification: { tokens: string; strong: MessageTag };
  extraction: { tokens: string; strong: MessageTag };
  assessment: { tokens: string; strong: MessageTag };
  summarization: { tokens: string; strong: MessageTag };
}>({
  documentId: {
    id: 'capacityPlanning.documentPicker.column.documentId',
    defaultMessage: 'Document ID',
    description:
      'Column header of the document table in the Select Documents dialog. The identifier of the document (its object key). Short.',
  },
  submitted: {
    id: 'capacityPlanning.documentPicker.column.submitted',
    defaultMessage: 'Submitted Date/Time',
    description: 'Column header of the document table in the Select Documents dialog: when the document was submitted. Short.',
  },
  documentClass: {
    id: 'capacityPlanning.documentPicker.column.documentClass',
    defaultMessage: 'Document Class',
    description: 'Column header of the document table in the Select Documents dialog: the document class (type) of the document. Short.',
  },
  multiSection: {
    id: 'capacityPlanning.documentPicker.multiSectionBadge',
    defaultMessage: 'Multi-section',
    description:
      'Badge next to a document class in the Select Documents dialog, for a document made of sections of several document types. Quoted by the explanation above the table.',
  },
  status: {
    id: 'capacityPlanning.documentPicker.column.status',
    defaultMessage: 'Status',
    description: 'Column header of the document table in the Select Documents dialog: the processing status of the document. Short.',
  },
  pages: {
    id: 'capacityPlanning.documentPicker.column.pages',
    defaultMessage: 'Pages',
    description: 'Column header of the document table in the Select Documents dialog: the average number of pages. Short.',
  },
  tokenUsage: {
    id: 'capacityPlanning.documentPicker.column.tokenUsage',
    defaultMessage: 'Token Usage',
    description: 'Column header of the document table in the Select Documents dialog: tokens the processing steps used. Short.',
  },
  ocr: {
    id: 'capacityPlanning.documentPicker.tokens.ocr',
    defaultMessage: '<strong>OCR:</strong> {tokens}',
    description:
      'Cell of the Token Usage column in the Select Documents dialog. {tokens} is a formatted number such as 1,250. <strong> marks the label. OCR names the text-recognition step.',
  },
  classification: {
    id: 'capacityPlanning.documentPicker.tokens.classification',
    defaultMessage: '<strong>Classification:</strong> {tokens}',
    description:
      'Cell of the Token Usage column in the Select Documents dialog. {tokens} is a formatted number such as 1,250. <strong> marks the label. Classification names a processing step.',
  },
  extraction: {
    id: 'capacityPlanning.documentPicker.tokens.extraction',
    defaultMessage: '<strong>Extraction:</strong> {tokens}',
    description:
      'Cell of the Token Usage column in the Select Documents dialog. {tokens} is a formatted number such as 1,250. <strong> marks the label. Extraction names a processing step.',
  },
  assessment: {
    id: 'capacityPlanning.documentPicker.tokens.assessment',
    defaultMessage: '<strong>Assessment:</strong> {tokens}',
    description:
      'Cell of the Token Usage column in the Select Documents dialog. {tokens} is a formatted number such as 1,250. <strong> marks the label. Assessment names a processing step.',
  },
  summarization: {
    id: 'capacityPlanning.documentPicker.tokens.summarization',
    defaultMessage: '<strong>Summarization:</strong> {tokens}',
    description:
      'Cell of the Token Usage column in the Select Documents dialog. {tokens} is a formatted number such as 1,250. <strong> marks the label. Summarization names a processing step.',
  },
});

const strongChunks = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

// The class names and the token counts are data of any length, so their cells wrap where they were
// cut. Two classes, « Health-Insurance-Claim-Form, DischargeSummary », and the badge after them need
// 431 px of the class column's 279, which hid the « Multisection » badge in both languages; the
// French counts, « OCR : 31 260 Classification : 0 Extraction : 100 352 Évaluation de la
// confiance : 0 », need 506 px of the token column's 429.
const WRAPPING_CELL: React.CSSProperties = { whiteSpace: 'normal', overflowWrap: 'anywhere' };

/**
 * A stored timestamp in the UI's date and time format and the browser's time zone, as the Document
 * List shows the same field; a value `Date` cannot read is shown as stored. Display only: the column
 * sorts, and the filter matches, on the stored value.
 */
const shownTime = (value: string | undefined, locale: Locale): string => {
  if (!value) return '-';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : formatDateTime(date, locale);
};

const COLUMN_DEFINITIONS = (configuration: Record<string, unknown> | null | undefined, locale: Locale, intl: IntlShape) => [
  {
    id: 'ObjectKey',
    header: intl.formatMessage(columnMessages.documentId),
    cell: (item: DocumentItem) => item.ObjectKey,
    sortingField: 'ObjectKey',
    width: 250,
  },
  {
    id: 'InitialEventTime',
    header: intl.formatMessage(columnMessages.submitted),
    cell: (item: DocumentItem) => shownTime(item.InitialEventTime, locale),
    sortingField: 'InitialEventTime',
    // Wide enough for the longest French date and header, « 2026-12-08 18 h 57 min 25 s » and
    // « Date et heure de soumission », which need 223 and 256 px in Open Sans; 200 cut both.
    width: 270,
  },
  {
    id: 'documentClass',
    header: intl.formatMessage(columnMessages.documentClass),
    cell: (item: DocumentItem) => (
      <div style={WRAPPING_CELL}>
        <Box>
          {item.documentClass}
          {item.isMultiClass && (
            <span style={{ marginLeft: '8px' }}>
              <Badge color="blue">{intl.formatMessage(columnMessages.multiSection)}</Badge>
            </span>
          )}
        </Box>
      </div>
    ),
    sortingField: 'documentClass',
    width: 300,
  },
  {
    id: 'ObjectStatus',
    header: intl.formatMessage(columnMessages.status),
    cell: (item: DocumentItem) => (item.ObjectStatus ? statusLabel(item.ObjectStatus, intl) : item.ObjectStatus),
    sortingField: 'ObjectStatus',
    // Sorted by the label shown, so a translated status is not ordered by its stored code.
    sortingComparator: compareByShownText(
      (item: DocumentItem) => (item.ObjectStatus ? statusLabel(item.ObjectStatus, intl) : ''),
      intl.locale,
      (item: DocumentItem) => item.ObjectStatus ?? '',
    ),
    width: 250,
  },
  {
    id: 'avgPages',
    header: intl.formatMessage(columnMessages.pages),
    cell: (item: DocumentItem) => (item.metering?.avgPages as string | number) || '-',
    sortingField: 'avgPages',
    // 104 rather than 80: the header « Pages », as in English, is 40 px wide and the header cell
    // takes 60 px of the column for its padding and the sort button, so 80 showed « P... » in both
    // languages. 40 + 60 = 100, plus 4 px to spare.
    width: 104,
  },
  {
    id: 'tokens',
    header: intl.formatMessage(columnMessages.tokenUsage),
    cell: (item: DocumentItem) => (
      <div style={WRAPPING_CELL}>
        <Box fontSize="body-s">
          {(configuration as { ocr?: { backend?: string } } | null)?.ocr?.backend === 'bedrock' && item.metering?.ocrTokens != null && (
            <span style={{ marginRight: '8px' }}>
              {intl.formatMessage(columnMessages.ocr, {
                tokens: formatNumber(Number(item.metering.ocrTokens), locale),
                strong: strongChunks,
              })}
            </span>
          )}
          {item.metering?.classificationTokens != null && (
            <span style={{ marginRight: '8px' }}>
              {intl.formatMessage(columnMessages.classification, {
                tokens: formatNumber(Number(item.metering.classificationTokens), locale),
                strong: strongChunks,
              })}
            </span>
          )}
          {item.metering?.extractionTokens != null && (
            <span style={{ marginRight: '8px' }}>
              {intl.formatMessage(columnMessages.extraction, {
                tokens: formatNumber(Number(item.metering.extractionTokens), locale),
                strong: strongChunks,
              })}
            </span>
          )}
          {item.metering?.assessmentTokens != null && (
            <span style={{ marginRight: '8px' }}>
              {intl.formatMessage(columnMessages.assessment, {
                tokens: formatNumber(Number(item.metering.assessmentTokens), locale),
                strong: strongChunks,
              })}
            </span>
          )}
          {item.metering?.summarizationTokens != null && Number(item.metering?.summarizationTokens) > 0 && (
            <span style={{ marginRight: '8px' }}>
              {intl.formatMessage(columnMessages.summarization, {
                tokens: formatNumber(Number(item.metering.summarizationTokens), locale),
                strong: strongChunks,
              })}
            </span>
          )}
        </Box>
      </div>
    ),
    width: 450,
  },
];

const messages = defineMessages<{
  title: NoMessageValues;
  intro: NoMessageValues;
  multiSectionNote: { readonly strong: MessageTag };
  emptyTitle: NoMessageValues;
  emptyBody: NoMessageValues;
  noMatchTitle: NoMessageValues;
  noMatchBody: NoMessageValues;
  clearFilter: NoMessageValues;
  selectedCounter: { readonly count: number };
  totalCounter: { readonly count: number };
  loadPeriod: { readonly period: string };
  refresh: NoMessageValues;
  useSelectedHeader: { readonly count: number };
  useSelectedFooter: { readonly count: number };
  cancel: NoMessageValues;
  loading: NoMessageValues;
  selectRow: { readonly documentId: string };
  selectAll: NoMessageValues;
  selectionGroup: NoMessageValues;
  filterAria: NoMessageValues;
  filterPlaceholder: NoMessageValues;
  matchCount: { readonly count: number };
  nextPage: NoMessageValues;
  previousPage: NoMessageValues;
  pageNumber: { readonly pageNumber: number };
}>({
  title: {
    id: 'capacityPlanning.documentPicker.title',
    defaultMessage: 'Select Documents to Populate Tokens',
    description: 'Title of the dialog opened by "Populate tokens from Documents" on the Capacity Planning page.',
  },
  intro: {
    id: 'capacityPlanning.documentPicker.intro',
    defaultMessage:
      'Select documents to automatically populate token usage values from their metering data. You can select multiple documents - if multiple documents have the same document class, the last selected will be used.',
    description: 'Explanation at the top of the Select Documents dialog.',
  },
  multiSectionNote: {
    id: 'capacityPlanning.documentPicker.multiSectionNote',
    defaultMessage:
      '<strong>Multi-section documents:</strong> Documents with a "Multi-section" badge contain multiple document types (e.g., a packet with W2, Paystub, and Bank Statement). When selected, these create one row per document type with token values divided equally as estimates.',
    description:
      'Note under the explanation in the Select Documents dialog. <strong> marks the lead-in. "Multi-section" quotes the badge shown in the Document Class column; keep the two the same. W2 is a US tax form.',
  },
  emptyTitle: {
    id: 'capacityPlanning.documentPicker.emptyTitle',
    defaultMessage: 'No documents found',
    description: 'Bold line shown in the document table of the Select Documents dialog when there are no documents.',
  },
  emptyBody: {
    id: 'capacityPlanning.documentPicker.emptyBody',
    defaultMessage: 'No processed documents with metering data available.',
    description: 'Text under "No documents found" in the document table of the Select Documents dialog.',
  },
  noMatchTitle: {
    id: 'capacityPlanning.documentPicker.noMatchTitle',
    defaultMessage: 'No matches',
    description: 'Bold line shown in the document table of the Select Documents dialog when the text filter matches no document.',
  },
  noMatchBody: {
    id: 'capacityPlanning.documentPicker.noMatchBody',
    defaultMessage: 'No documents match the filter criteria.',
    description: 'Text under "No matches" in the document table of the Select Documents dialog.',
  },
  clearFilter: {
    id: 'capacityPlanning.documentPicker.clearFilter',
    defaultMessage: 'Clear filter',
    description: 'Button under "No matches" in the Select Documents dialog. Empties the text filter. Short.',
  },
  selectedCounter: {
    id: 'capacityPlanning.documentPicker.selectedCounter',
    defaultMessage: '({count, plural, one {# selected} other {# selected}})',
    description:
      'Counter beside the title of the Select Documents dialog while documents are selected. {count} is the number selected, such as 3. English says selected for any count; a translation makes it agree.',
  },
  totalCounter: {
    id: 'capacityPlanning.documentPicker.totalCounter',
    defaultMessage: '({count})',
    description:
      'Counter beside the title of the Select Documents dialog while no document is selected. {count} is the number of documents listed.',
  },
  loadPeriod: {
    id: 'capacityPlanning.documentPicker.loadPeriod',
    defaultMessage: 'Load: {period}',
    description:
      'Button in the header of the Select Documents dialog that opens the time-period menu. {period} is the chosen period, such as "1 day" or "2024-01-01 → 2024-01-31". Short.',
  },
  refresh: {
    id: 'capacityPlanning.documentPicker.refresh',
    defaultMessage: 'Refresh documents',
    description: 'Accessible name of the icon-only refresh button in the header of the Select Documents dialog.',
  },
  useSelectedHeader: {
    id: 'capacityPlanning.documentPicker.useSelectedHeader',
    defaultMessage: 'Use Selected ({count})',
    description: 'Button in the header of the Select Documents dialog. Uses the selected documents. {count} is the number selected. Short.',
  },
  useSelectedFooter: {
    id: 'capacityPlanning.documentPicker.useSelectedFooter',
    defaultMessage: 'Use Selected Documents ({count})',
    description:
      'Primary button in the footer of the Select Documents dialog. Uses the selected documents. {count} is the number selected. Short.',
  },
  cancel: {
    id: 'capacityPlanning.documentPicker.cancel',
    defaultMessage: 'Cancel',
    description: 'Button in the footer of the Select Documents dialog. Closes it without using the selection. Short.',
  },
  loading: {
    id: 'capacityPlanning.documentPicker.loading',
    defaultMessage: 'Loading documents',
    description: 'Text shown in the document table of the Select Documents dialog while documents load.',
  },
  selectRow: {
    id: 'capacityPlanning.documentPicker.selectRow',
    defaultMessage: 'select {documentId}',
    description:
      'Accessible name of the checkbox of one row in the document table. {documentId} is the document identifier, which stays as is.',
  },
  selectAll: {
    id: 'capacityPlanning.documentPicker.selectAll',
    defaultMessage: 'select all',
    description: 'Accessible name of the checkbox in the header of the document table that selects every row.',
  },
  selectionGroup: {
    id: 'capacityPlanning.documentPicker.selectionGroup',
    defaultMessage: 'Document selection',
    description: 'Accessible name of the group of selection checkboxes of the document table.',
  },
  filterAria: {
    id: 'capacityPlanning.documentPicker.filterAria',
    defaultMessage: 'Filter documents',
    description: 'Accessible name of the text filter above the document table in the Select Documents dialog.',
  },
  filterPlaceholder: {
    id: 'capacityPlanning.documentPicker.filterPlaceholder',
    defaultMessage: 'Find documents',
    description: 'Placeholder of the text filter above the document table in the Select Documents dialog. Short.',
  },
  matchCount: {
    id: 'capacityPlanning.documentPicker.matchCount',
    defaultMessage: '{count, plural, one {# match} other {# matches}}',
    description: 'Result count shown beside the text filter in the Select Documents dialog. {count} is the number of documents that match.',
  },
  nextPage: {
    id: 'capacityPlanning.documentPicker.nextPage',
    defaultMessage: 'Next page',
    description: 'Accessible name of the next-page button of the document table pagination.',
  },
  previousPage: {
    id: 'capacityPlanning.documentPicker.previousPage',
    defaultMessage: 'Previous page',
    description: 'Accessible name of the previous-page button of the document table pagination.',
  },
  pageNumber: {
    id: 'capacityPlanning.documentPicker.pageNumber',
    defaultMessage: 'Page {pageNumber}',
    description: 'Accessible name of a page-number button of the document table pagination. {pageNumber} is the page, such as 2.',
  },
});

const DocumentPickerModal = ({
  visible,
  onDismiss,
  recentDocuments,
  selectedDocuments,
  setSelectedDocuments,
  onUseSelectedDocuments,
  onUseDocument: _onUseDocument,
  configuration = null,
  periodsToLoad = 6,
  setPeriodsToLoad = null,
  customDateRange = null,
  onCustomDateRange = null,
  loading = false,
  onRefresh = null,
  samplingNote = null,
}: DocumentPickerModalProps) => {
  const { locale } = useFormatters();
  const intl = useIntl();
  const [preferences, _setPreferences] = useState({
    pageSize: 10,
    wrapLines: false,
  });

  // Handle time period dropdown changes
  const handlePeriodChange = ({ detail }: { detail: { id: string } }) => {
    const { id } = detail;
    if (id === 'custom-range') {
      if (onCustomDateRange) {
        onCustomDateRange();
      }
      return;
    }
    const shardCount = TIME_PERIOD_DROPDOWN_CONFIG[id].count;
    if (setPeriodsToLoad) {
      setPeriodsToLoad(shardCount);
    }
  };

  const timePeriodItems = TIME_PERIOD_DROPDOWN_KEYS.map((k) => ({
    id: k,
    count: TIME_PERIOD_DROPDOWN_CONFIG[k].count,
    text: intl.formatMessage(TIME_PERIOD_DROPDOWN_CONFIG[k].text),
  }));

  // Get display text for time range dropdown
  const getDisplayText = () => {
    if (customDateRange) {
      const start = new Date(customDateRange.startDateTime);
      const end = new Date(customDateRange.endDateTime);
      const formatDate = (d: Date) =>
        `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`;
      return `${formatDate(start)} → ${formatDate(end)}`;
    }
    const matchingItem = timePeriodItems.find((i) => i.count === periodsToLoad);
    return matchingItem?.text ?? intl.formatMessage(periodMessages.day1);
  };

  const { items, actions, filteredItemsCount, collectionProps, filterProps, paginationProps } = useLocaleCollection(recentDocuments, {
    filtering: {
      empty: (
        <Box textAlign="center" color="text-body-secondary">
          <b>{intl.formatMessage(messages.emptyTitle)}</b>
          <Box variant="p" color="inherit">
            {intl.formatMessage(messages.emptyBody)}
          </Box>
        </Box>
      ),
      noMatch: (
        <Box textAlign="center" color="text-body-secondary">
          <b>{intl.formatMessage(messages.noMatchTitle)}</b>
          <Box variant="p" color="inherit">
            {intl.formatMessage(messages.noMatchBody)}
          </Box>
          <Button onClick={() => actions.setFiltering('')}>{intl.formatMessage(messages.clearFilter)}</Button>
        </Box>
      ),
    },
    pagination: { pageSize: preferences.pageSize },
    sorting: { defaultState: { sortingColumn: { sortingField: 'InitialEventTime' }, isDescending: true } },
    selection: {
      keepSelection: true,
      trackBy: 'ObjectKey',
    },
  });

  // Sync selection with parent state
  const handleSelectionChange = ({ detail }: { detail: { selectedItems: DocumentItem[] } }) => {
    setSelectedDocuments(detail.selectedItems);
  };

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      header={
        <Header
          counter={
            selectedDocuments.length > 0
              ? intl.formatMessage(messages.selectedCounter, { count: selectedDocuments.length })
              : intl.formatMessage(messages.totalCounter, { count: recentDocuments.length })
          }
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              {setPeriodsToLoad && (
                <ButtonDropdown loading={loading} onItemClick={handlePeriodChange} items={timePeriodItems}>
                  {intl.formatMessage(messages.loadPeriod, { period: getDisplayText() })}
                </ButtonDropdown>
              )}
              {onRefresh && (
                <Button
                  iconName="refresh"
                  variant="normal"
                  loading={loading}
                  onClick={onRefresh}
                  ariaLabel={intl.formatMessage(messages.refresh)}
                />
              )}
              {selectedDocuments.length > 0 && (
                <Button variant="primary" onClick={onUseSelectedDocuments}>
                  {intl.formatMessage(messages.useSelectedHeader, { count: selectedDocuments.length })}
                </Button>
              )}
            </SpaceBetween>
          }
        >
          {intl.formatMessage(messages.title)}
        </Header>
      }
      size="max"
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss}>
              {intl.formatMessage(messages.cancel)}
            </Button>
            {selectedDocuments.length > 0 && (
              <Button variant="primary" onClick={onUseSelectedDocuments}>
                {intl.formatMessage(messages.useSelectedFooter, { count: selectedDocuments.length })}
              </Button>
            )}
          </SpaceBetween>
        </Box>
      }
    >
      <SpaceBetween size="m">
        {samplingNote && <Alert type="info">{samplingNote}</Alert>}
        <Box>{intl.formatMessage(messages.intro)}</Box>
        <Box fontSize="body-s" color="text-body-secondary">
          <FormattedMessage {...messages.multiSectionNote} values={{ strong: strongChunks }} />
        </Box>

        <Table
          {...collectionProps}
          onSelectionChange={handleSelectionChange}
          selectedItems={selectedDocuments}
          columnDefinitions={COLUMN_DEFINITIONS(configuration, locale, intl)}
          items={items}
          loading={loading || false}
          loadingText={intl.formatMessage(messages.loading)}
          selectionType="multi"
          trackBy="ObjectKey"
          ariaLabels={{
            itemSelectionLabel: (data, row) => intl.formatMessage(messages.selectRow, { documentId: row.ObjectKey }),
            allItemsSelectionLabel: () => intl.formatMessage(messages.selectAll),
            selectionGroupLabel: intl.formatMessage(messages.selectionGroup),
          }}
          filter={
            <TextFilter
              {...filterProps}
              filteringAriaLabel={intl.formatMessage(messages.filterAria)}
              filteringPlaceholder={intl.formatMessage(messages.filterPlaceholder)}
              countText={intl.formatMessage(messages.matchCount, { count: filteredItemsCount ?? 0 })}
            />
          }
          wrapLines={preferences.wrapLines}
          pagination={
            <Pagination
              {...paginationProps}
              ariaLabels={{
                nextPageLabel: intl.formatMessage(messages.nextPage),
                previousPageLabel: intl.formatMessage(messages.previousPage),
                pageLabel: (pageNumber) => intl.formatMessage(messages.pageNumber, { pageNumber }),
              }}
            />
          }
          variant="embedded"
          stickyHeader
          resizableColumns
        />
      </SpaceBetween>
    </Modal>
  );
};

export default DocumentPickerModal;
