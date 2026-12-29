// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Redaction Report — a metadata-only audit view of documents the preprocessing
 * hook has redacted. NO PII is shown (the audit table stores none): per-document
 * PII count, mode, source/redacted keys, companion profile, timestamp.
 *
 * Table UX mirrors the host Document List: resizable columns, pagination,
 * column selection + page-size preferences (persisted in localStorage), text
 * filter, and sorting. The "PII mapping" column is kept near the front so the
 * RBAC-gated "View mapping" action is visible without horizontal scrolling.
 */

import React, { useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  CollectionPreferences,
  Container,
  Header,
  Modal,
  Pagination,
  Select,
  SpaceBetween,
  Spinner,
  StatusIndicator,
  Table,
  TextFilter,
} from '@cloudscape-design/components';
import { useCollection } from '@cloudscape-design/collection-hooks';

import type { ApiClient } from './api';
import { defineMessages, errorText, type MessageDescriptor, type NoMessageValues, type Text } from './i18n.generated';
import type { RedactionRow } from './types';

const messages = defineMessages<{
  reportInactiveHeader: NoMessageValues;
  reportInactiveBody: NoMessageValues;
  reportTitle: NoMessageValues;
  reportDescription: { readonly count: string | number };
  reportWindowAriaLabel: NoMessageValues;
  reportRefreshAriaLabel: NoMessageValues;
  reportErrorHeader: NoMessageValues;
  reportEmpty: NoMessageValues;
  reportFilterAriaLabel: NoMessageValues;
  reportFilterPlaceholder: NoMessageValues;
  reportCountText: { readonly count: number };
  prefsTitle: NoMessageValues;
  prefsConfirm: NoMessageValues;
  prefsCancel: NoMessageValues;
  prefsPageSize: NoMessageValues;
  prefsPageSizeOption: { readonly count: number };
  prefsWrapLabel: NoMessageValues;
  prefsWrapDescription: NoMessageValues;
  prefsColumnsTitle: NoMessageValues;
  prefsColumnsGroup: NoMessageValues;
  windowTwoHours: NoMessageValues;
  windowFourHours: NoMessageValues;
  windowEightHours: NoMessageValues;
  windowOneDay: NoMessageValues;
  windowTwoDays: NoMessageValues;
  windowOneWeek: NoMessageValues;
  windowTwoWeeks: NoMessageValues;
  windowThirtyDays: NoMessageValues;
  columnDocument: NoMessageValues;
  columnMapping: NoMessageValues;
  columnPiiCount: NoMessageValues;
  columnMode: NoMessageValues;
  columnAttributes: NoMessageValues;
  columnWhen: NoMessageValues;
  columnProcessedAs: NoMessageValues;
  columnRedactedCopy: NoMessageValues;
  modeRedactStop: NoMessageValues;
  modeRedactContinue: NoMessageValues;
  attributesCarried: NoMessageValues;
  attributesCarriedTrimmed: NoMessageValues;
  attributesDropped: NoMessageValues;
  viewMapping: NoMessageValues;
  mappingNotStored: NoMessageValues;
  mappingTitle: NoMessageValues;
  mappingClose: NoMessageValues;
  mappingWarning: NoMessageValues;
  mappingEmpty: NoMessageValues;
  mappingColumnOriginal: NoMessageValues;
  mappingColumnSynthetic: NoMessageValues;
}>({
  reportInactiveHeader: {
    id: 'extensions.piiAnonymizer.report.inactiveHeader',
    defaultMessage: 'Subscription not active',
    description: 'Heading of the notice shown in the Redaction Report tab when the extension subscription is not active.',
  },
  reportInactiveBody: {
    id: 'extensions.piiAnonymizer.report.inactiveBody',
    defaultMessage: 'Activate the subscription to view redaction activity.',
    description: 'Text of the notice shown in the Redaction Report tab when the extension subscription is not active.',
  },
  reportTitle: {
    id: 'extensions.piiAnonymizer.report.title',
    defaultMessage: 'Redaction Report',
    description: 'Title of the Redaction Report tab, above the table of redacted documents.',
  },
  reportDescription: {
    id: 'extensions.piiAnonymizer.report.description',
    defaultMessage: 'Metadata-only audit of redacted documents — no PII is stored or shown. {count} PII items redacted in view.',
    description:
      'Line under the title of the Redaction Report tab. {count} is how many PII items were redacted in the documents of the table, already written with the digit grouping of the UI language, such as 1,042. PII means personally identifiable information.',
  },
  reportWindowAriaLabel: {
    id: 'extensions.piiAnonymizer.report.windowAriaLabel',
    defaultMessage: 'Time window filter',
    description: 'Accessibility label (not shown) of the drop-down of the Redaction Report that picks how far back documents are listed.',
  },
  reportRefreshAriaLabel: {
    id: 'extensions.piiAnonymizer.report.refreshAriaLabel',
    defaultMessage: 'Refresh redaction report',
    description: 'Accessibility label (not shown) of the icon button of the Redaction Report that reloads the table.',
  },
  reportErrorHeader: {
    id: 'extensions.piiAnonymizer.report.errorHeader',
    defaultMessage: 'Could not load report',
    description: 'Heading of the red error box of the Redaction Report tab; the error text is under it.',
  },
  reportEmpty: {
    id: 'extensions.piiAnonymizer.report.empty',
    defaultMessage: 'No documents redacted yet.',
    description: 'Text of the empty Redaction Report table.',
  },
  reportFilterAriaLabel: {
    id: 'extensions.piiAnonymizer.report.filterAriaLabel',
    defaultMessage: 'Filter redacted documents',
    description: 'Accessibility label (not shown) of the text filter above the Redaction Report table.',
  },
  reportFilterPlaceholder: {
    id: 'extensions.piiAnonymizer.report.filterPlaceholder',
    defaultMessage: 'Find documents',
    description: 'Placeholder of the text filter above the Redaction Report table.',
  },
  reportCountText: {
    id: 'extensions.piiAnonymizer.report.countText',
    defaultMessage: '{count, plural, one {# match} other {# matches}}',
    description: 'Count shown next to the text filter of the Redaction Report table. {count} is how many table rows match the filter, such as 0, 1 or 12.',
  },
  prefsTitle: {
    id: 'extensions.piiAnonymizer.report.prefsTitle',
    defaultMessage: 'Preferences',
    description: 'Title of the preferences dialog of the Redaction Report table.',
  },
  prefsConfirm: {
    id: 'extensions.piiAnonymizer.report.prefsConfirm',
    defaultMessage: 'Confirm',
    description: 'Button of the preferences dialog of the Redaction Report table that saves the choices.',
  },
  prefsCancel: {
    id: 'extensions.piiAnonymizer.report.prefsCancel',
    defaultMessage: 'Cancel',
    description: 'Button of the preferences dialog of the Redaction Report table that closes it without saving.',
  },
  prefsPageSize: {
    id: 'extensions.piiAnonymizer.report.prefsPageSize',
    defaultMessage: 'Page size',
    description: 'Heading of the page size choices in the preferences dialog of the Redaction Report table.',
  },
  prefsPageSizeOption: {
    id: 'extensions.piiAnonymizer.report.prefsPageSizeOption',
    defaultMessage: '{count, plural, one {# document} other {# documents}}',
    description: 'Page size choice in the preferences dialog of the Redaction Report table. {count} is the number of rows per page: 10, 25 or 50.',
  },
  prefsWrapLabel: {
    id: 'extensions.piiAnonymizer.report.prefsWrapLabel',
    defaultMessage: 'Wrap lines',
    description: 'Label of the check box in the preferences dialog of the Redaction Report table that wraps long values onto several lines.',
  },
  prefsWrapDescription: {
    id: 'extensions.piiAnonymizer.report.prefsWrapDescription',
    defaultMessage: 'Wrap long values (e.g. document keys) onto multiple lines',
    description: 'Help text of the Wrap lines check box. A document key is the storage path of a document.',
  },
  prefsColumnsTitle: {
    id: 'extensions.piiAnonymizer.report.prefsColumnsTitle',
    defaultMessage: 'Select visible columns',
    description: 'Heading of the column choices in the preferences dialog of the Redaction Report table.',
  },
  prefsColumnsGroup: {
    id: 'extensions.piiAnonymizer.report.prefsColumnsGroup',
    defaultMessage: 'Report columns',
    description: 'Name of the group of columns in the column choices of the preferences dialog of the Redaction Report table.',
  },
  windowTwoHours: {
    id: 'extensions.piiAnonymizer.window.twoHours',
    defaultMessage: '2 hrs',
    description: 'Option of the time window drop-down of the Redaction Report: documents of the last 2 hours. hrs is short for hours.',
  },
  windowFourHours: {
    id: 'extensions.piiAnonymizer.window.fourHours',
    defaultMessage: '4 hrs',
    description: 'Option of the time window drop-down of the Redaction Report: documents of the last 4 hours. hrs is short for hours.',
  },
  windowEightHours: {
    id: 'extensions.piiAnonymizer.window.eightHours',
    defaultMessage: '8 hrs',
    description: 'Option of the time window drop-down of the Redaction Report: documents of the last 8 hours. hrs is short for hours.',
  },
  windowOneDay: {
    id: 'extensions.piiAnonymizer.window.oneDay',
    defaultMessage: '1 day',
    description: 'Option of the time window drop-down of the Redaction Report: documents of the last day.',
  },
  windowTwoDays: {
    id: 'extensions.piiAnonymizer.window.twoDays',
    defaultMessage: '2 days',
    description: 'Option of the time window drop-down of the Redaction Report: documents of the last 2 days.',
  },
  windowOneWeek: {
    id: 'extensions.piiAnonymizer.window.oneWeek',
    defaultMessage: '1 week',
    description: 'Option of the time window drop-down of the Redaction Report: documents of the last week.',
  },
  windowTwoWeeks: {
    id: 'extensions.piiAnonymizer.window.twoWeeks',
    defaultMessage: '2 weeks',
    description: 'Option of the time window drop-down of the Redaction Report: documents of the last 2 weeks.',
  },
  windowThirtyDays: {
    id: 'extensions.piiAnonymizer.window.thirtyDays',
    defaultMessage: '30 days',
    description: 'Option of the time window drop-down of the Redaction Report: documents of the last 30 days.',
  },
  columnDocument: {
    id: 'extensions.piiAnonymizer.column.document',
    defaultMessage: 'Document',
    description: 'Column header of the Redaction Report table: the document name. Also an option of the column choices of the preferences dialog.',
  },
  columnMapping: {
    id: 'extensions.piiAnonymizer.column.mapping',
    defaultMessage: 'PII mapping',
    description:
      'Column header of the Redaction Report table: the real-to-fake value map of the document. Also an option of the column choices of the preferences dialog. PII means personally identifiable information.',
  },
  columnPiiCount: {
    id: 'extensions.piiAnonymizer.column.piiCount',
    defaultMessage: 'PII redacted',
    description:
      'Column header of the Redaction Report table: how many PII items were redacted in the document. Also an option of the column choices of the preferences dialog.',
  },
  columnMode: {
    id: 'extensions.piiAnonymizer.column.mode',
    defaultMessage: 'Mode',
    description: 'Column header of the Redaction Report table: the redaction mode used. Also an option of the column choices of the preferences dialog.',
  },
  columnAttributes: {
    id: 'extensions.piiAnonymizer.column.attributes',
    defaultMessage: 'Attributes',
    description:
      'Column header of the Redaction Report table: whether the document attributes reached the redacted copy. Also an option of the column choices of the preferences dialog.',
  },
  columnWhen: {
    id: 'extensions.piiAnonymizer.column.when',
    defaultMessage: 'When',
    description: 'Column header of the Redaction Report table: the date and time of the redaction. Also an option of the column choices of the preferences dialog.',
  },
  columnProcessedAs: {
    id: 'extensions.piiAnonymizer.column.processedAs',
    defaultMessage: 'Processed as',
    description:
      'Column header of the Redaction Report table: the name of the configuration profile that processed the redacted copy. Also an option of the column choices of the preferences dialog.',
  },
  columnRedactedCopy: {
    id: 'extensions.piiAnonymizer.column.redactedCopy',
    defaultMessage: 'Redacted copy',
    description: 'Column header of the Redaction Report table: the storage path of the redacted copy. Also an option of the column choices of the preferences dialog.',
  },
  modeRedactStop: {
    id: 'extensions.piiAnonymizer.cell.redactStop',
    defaultMessage: 'Redact & stop',
    description: 'Cell of the Mode column of the Redaction Report table: the document was redacted in the mode Redact copy and stop. A short form of that mode name.',
  },
  modeRedactContinue: {
    id: 'extensions.piiAnonymizer.cell.redactContinue',
    defaultMessage: 'Redact & continue',
    description: 'Cell of the Mode column of the Redaction Report table: the document was redacted in the mode Redact copy and continue. A short form of that mode name.',
  },
  attributesCarried: {
    id: 'extensions.piiAnonymizer.cell.carried',
    defaultMessage: 'Carried',
    description: 'Cell of the Attributes column of the Redaction Report table: the original document attributes reached the redacted copy.',
  },
  attributesCarriedTrimmed: {
    id: 'extensions.piiAnonymizer.cell.carriedTrimmed',
    defaultMessage: 'Carried, trimmed',
    description:
      'Cell of the Attributes column of the Redaction Report table: the attributes reached the redacted copy, but extra spaces in a value were collapsed.',
  },
  attributesDropped: {
    id: 'extensions.piiAnonymizer.cell.dropped',
    defaultMessage: 'Dropped',
    description: 'Cell of the Attributes column of the Redaction Report table: the attributes did not reach the redacted copy.',
  },
  viewMapping: {
    id: 'extensions.piiAnonymizer.cell.viewMapping',
    defaultMessage: 'View mapping',
    description: 'Link in the PII mapping column of the Redaction Report table that opens the real-to-fake value map of the document.',
  },
  mappingNotStored: {
    id: 'extensions.piiAnonymizer.cell.notStored',
    defaultMessage: 'not stored',
    description: 'Cell of the PII mapping column of the Redaction Report table: no value map was saved for the document.',
  },
  mappingTitle: {
    id: 'extensions.piiAnonymizer.mapping.title',
    defaultMessage: 'PII mapping (sensitive)',
    description: 'Title of the dialog that shows the real-to-fake value map of a document. PII means personally identifiable information.',
  },
  mappingClose: {
    id: 'extensions.piiAnonymizer.mapping.close',
    defaultMessage: 'Close',
    description: 'Button that closes the PII mapping dialog.',
  },
  mappingWarning: {
    id: 'extensions.piiAnonymizer.mapping.warning',
    defaultMessage:
      'This is the original→synthetic mapping — it contains the real PII. You can see it because you have access to the configuration profile that processed the original document.',
    description: 'Warning at the top of the PII mapping dialog. PII means personally identifiable information.',
  },
  mappingEmpty: {
    id: 'extensions.piiAnonymizer.mapping.empty',
    defaultMessage: 'No mapping entries.',
    description: 'Text of the empty table of the PII mapping dialog.',
  },
  mappingColumnOriginal: {
    id: 'extensions.piiAnonymizer.mapping.columnOriginal',
    defaultMessage: 'Original',
    description: 'Column header of the table of the PII mapping dialog: the real value found in the document.',
  },
  mappingColumnSynthetic: {
    id: 'extensions.piiAnonymizer.mapping.columnSynthetic',
    defaultMessage: 'Synthetic replacement',
    description: 'Column header of the table of the PII mapping dialog: the fake value that replaced the real one.',
  },
});

// Mirrors the host Document List "Load:" time-period dropdown
// (TIME_PERIOD_DROPDOWN_CONFIG in src/ui/.../documents-table-config.tsx),
// expressed as feature-API window strings (^(\d+)([hdw])$). The host default
// is 2 hours, so it is listed first and used as the initial selection.
// Values and messages only: the labels are worded at render.
const WINDOW_OPTIONS: Array<{ value: string; label: MessageDescriptor<NoMessageValues> }> = [
  { value: '2h', label: messages.windowTwoHours },
  { value: '4h', label: messages.windowFourHours },
  { value: '8h', label: messages.windowEightHours },
  { value: '24h', label: messages.windowOneDay },
  { value: '2d', label: messages.windowTwoDays },
  { value: '1w', label: messages.windowOneWeek },
  { value: '2w', label: messages.windowTwoWeeks },
  { value: '30d', label: messages.windowThirtyDays },
];

const PAGE_SIZES = [10, 25, 50];

/** The table's columns, worded in the UI's language. `onViewMapping` opens the mapping dialog. */
function buildColumns(text: Text, onViewMapping: (docId: string) => void) {
  return [
    {
      id: 'documentId',
      header: text.t(messages.columnDocument),
      cell: (r: RedactionRow) => r.documentId,
      sortingField: 'documentId',
      minWidth: 160,
    },
    {
      id: 'mapping',
      header: text.t(messages.columnMapping),
      cell: (r: RedactionRow): React.ReactNode =>
        r.mappingStored ? (
          <Button variant="inline-link" onClick={() => onViewMapping(r.documentId)}>
            {text.t(messages.viewMapping)}
          </Button>
        ) : (
          <Box color="text-status-inactive">{text.t(messages.mappingNotStored)}</Box>
        ),
      minWidth: 130,
    },
    {
      id: 'piiCount',
      header: text.t(messages.columnPiiCount),
      cell: (r: RedactionRow) => text.number(r.piiCount ?? 0),
      sortingField: 'piiCount',
      // Wide enough for « Renseignements » on one line beside the sort arrow: at 160 the header
      // « Renseignements personnels caviardés » broke inside that word. The When and Processed as
      // columns give back the room, so the table still fits a 1,600 px window with the navigation open.
      minWidth: 190,
    },
    {
      id: 'mode',
      header: text.t(messages.columnMode),
      cell: (r: RedactionRow) =>
        r.mode === 'redactcopy_and_stop' ? (
          <StatusIndicator type="info">{text.t(messages.modeRedactStop)}</StatusIndicator>
        ) : (
          <StatusIndicator type="success">{text.t(messages.modeRedactContinue)}</StatusIndicator>
        ),
      minWidth: 150,
    },
    {
      id: 'attributesCarried',
      header: text.t(messages.columnAttributes),
      // Whether the original's document attributes reached the redacted copy. In
      // "Redact & stop" mode the original is deleted, so "Dropped" means the copy
      // is the only record left and it has none.
      cell: (r: RedactionRow) => {
        switch (r.attributesCarried) {
          case 'inline':
          case 'sidecar':
            return <StatusIndicator type="success">{text.t(messages.attributesCarried)}</StatusIndicator>;
          case 'inline-trimmed':
            // Carried, but a value's leading, trailing or repeated whitespace was
            // collapsed: inline metadata cannot hold it and no sidecar could be written.
            return <StatusIndicator type="warning">{text.t(messages.attributesCarriedTrimmed)}</StatusIndicator>;
          case 'dropped':
            return <StatusIndicator type="warning">{text.t(messages.attributesDropped)}</StatusIndicator>;
          default:
            return '—';
        }
      },
      minWidth: 110,
    },
    {
      id: 'createdAt',
      header: text.t(messages.columnWhen),
      cell: (r: RedactionRow) => r.createdAt,
      sortingField: 'createdAt',
      minWidth: 160,
    },
    {
      id: 'companionConfigVersion',
      header: text.t(messages.columnProcessedAs),
      cell: (r: RedactionRow) => r.companionConfigVersion || '—',
      minWidth: 130,
    },
    {
      id: 'redactedKey',
      header: text.t(messages.columnRedactedCopy),
      cell: (r: RedactionRow) => r.redactedKey || '—',
      minWidth: 180,
    },
  ];
}

// "Redacted copy" (usually `<document>(REDACTED).<ext>`, derivable from the
// Document column) is hidden by default to keep the table narrow enough that
// every visible column — especially "PII mapping" — fits without scrolling.
const DEFAULT_PREFERENCES = {
  pageSize: 10,
  wrapLines: true,
  visibleContent: [
    'documentId',
    'mapping',
    'piiCount',
    'mode',
    'attributesCarried',
    'createdAt',
    'companionConfigVersion',
  ],
};

const PREFERENCES_STORAGE_KEY = 'pii-anonymizer-report-preferences';

type Preferences = typeof DEFAULT_PREFERENCES;

function loadPreferences(): Preferences {
  try {
    const raw = localStorage.getItem(PREFERENCES_STORAGE_KEY);
    if (raw) return { ...DEFAULT_PREFERENCES, ...JSON.parse(raw) };
  } catch {
    /* fall through to defaults */
  }
  return DEFAULT_PREFERENCES;
}

const RedactionReportView: React.FC<{ text: Text; api: ApiClient; enabled: boolean }> = ({
  text,
  api,
  enabled,
}) => {
  const [rows, setRows] = useState<RedactionRow[]>([]);
  const [totalPii, setTotalPii] = useState(0);
  const [loading, setLoading] = useState(false);
  // The caught error itself: worded where it is shown, a server's text as sent.
  const [error, setError] = useState<unknown>(null);
  // The window's value; the option is found in the options built for this render.
  const [timeWindowValue, setTimeWindowValue] = useState(WINDOW_OPTIONS[0].value);
  const [preferences, setPreferences] = useState<Preferences>(loadPreferences);
  // Mapping modal state
  const [mapDoc, setMapDoc] = useState<string | null>(null);
  const [mapRows, setMapRows] = useState<Array<{ original: string; synthetic: string }>>([]);
  const [mapLoading, setMapLoading] = useState(false);
  const [mapError, setMapError] = useState<unknown>(null);

  function savePreferences(p: Preferences) {
    setPreferences(p);
    try {
      localStorage.setItem(PREFERENCES_STORAGE_KEY, JSON.stringify(p));
    } catch {
      /* preferences just won't persist */
    }
  }

  function viewMapping(docId: string) {
    setMapDoc(docId);
    setMapRows([]);
    setMapError(null);
    setMapLoading(true);
    api
      .getMapping(docId)
      .then((m) => {
        const entries = Object.entries(m.mapping || {}).map(([original, synthetic]) => ({
          original,
          synthetic: String(synthetic),
        }));
        setMapRows(entries);
      })
      .catch((e: unknown) => setMapError(e))
      .finally(() => setMapLoading(false));
  }

  const load = React.useCallback(() => {
    if (!enabled) return;
    setLoading(true);
    setError(null);
    api
      .listReport({ window: timeWindowValue || undefined })
      .then((r) => {
        setRows(r.rows);
        setTotalPii(r.totalPiiRedacted);
      })
      .catch((e: unknown) => setError(e))
      .finally(() => setLoading(false));
  }, [api, enabled, timeWindowValue]);

  useEffect(load, [load]);

  const windowOptions = useMemo(() => WINDOW_OPTIONS.map((o) => ({ value: o.value, label: text.t(o.label) })), [text]);
  // viewMapping only sets state and calls `api`, so the columns follow the language and the client.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const columnDefinitions = useMemo(() => buildColumns(text, viewMapping), [text, api]);

  const { items, collectionProps, filterProps, paginationProps, filteredItemsCount } =
    useCollection(rows, {
      filtering: { empty: text.t(messages.reportEmpty) },
      pagination: { pageSize: preferences.pageSize },
      sorting: {
        defaultState: {
          sortingColumn: { sortingField: 'createdAt' },
          isDescending: true,
        },
      },
    });

  if (!enabled) {
    return (
      <Alert type="info" header={text.t(messages.reportInactiveHeader)}>
        {text.t(messages.reportInactiveBody)}
      </Alert>
    );
  }

  return (
    <Container
      header={
        <Header
          variant="h2"
          counter={`(${text.number(rows.length)})`}
          description={text.t(messages.reportDescription, { count: text.number(totalPii) })}
          actions={
            <SpaceBetween size="xs" direction="horizontal">
              <Select
                selectedOption={windowOptions.find((o) => o.value === timeWindowValue) ?? windowOptions[0]}
                onChange={({ detail }) => setTimeWindowValue(detail.selectedOption.value ?? WINDOW_OPTIONS[0].value)}
                options={windowOptions}
                ariaLabel={text.t(messages.reportWindowAriaLabel)}
              />
              <Button
                iconName="refresh"
                onClick={load}
                loading={loading}
                ariaLabel={text.t(messages.reportRefreshAriaLabel)}
              />
            </SpaceBetween>
          }
        >
          {text.t(messages.reportTitle)}
        </Header>
      }
    >
      {error !== null && (
        <Alert type="error" header={text.t(messages.reportErrorHeader)} dismissible onDismiss={() => setError(null)}>
          {errorText(text, error)}
        </Alert>
      )}
      {loading ? (
        <Spinner />
      ) : (
        <Table
          {...collectionProps}
          variant="embedded"
          items={items}
          columnDefinitions={columnDefinitions}
          visibleColumns={preferences.visibleContent}
          resizableColumns
          wrapLines={preferences.wrapLines}
          empty={
            <Box textAlign="center" color="inherit">
              {text.t(messages.reportEmpty)}
            </Box>
          }
          filter={
            <TextFilter
              {...filterProps}
              filteringAriaLabel={text.t(messages.reportFilterAriaLabel)}
              filteringPlaceholder={text.t(messages.reportFilterPlaceholder)}
              countText={text.t(messages.reportCountText, { count: filteredItemsCount ?? 0 })}
            />
          }
          pagination={<Pagination {...paginationProps} />}
          preferences={
            <CollectionPreferences
              title={text.t(messages.prefsTitle)}
              confirmLabel={text.t(messages.prefsConfirm)}
              cancelLabel={text.t(messages.prefsCancel)}
              preferences={preferences}
              onConfirm={({ detail }) => savePreferences(detail as Preferences)}
              pageSizePreference={{
                title: text.t(messages.prefsPageSize),
                options: PAGE_SIZES.map((n) => ({ value: n, label: text.t(messages.prefsPageSizeOption, { count: n }) })),
              }}
              wrapLinesPreference={{
                label: text.t(messages.prefsWrapLabel),
                description: text.t(messages.prefsWrapDescription),
              }}
              visibleContentPreference={{
                title: text.t(messages.prefsColumnsTitle),
                options: [
                  {
                    label: text.t(messages.prefsColumnsGroup),
                    options: columnDefinitions.map((c) => ({
                      id: c.id,
                      label: c.header,
                      editable: c.id !== 'documentId',
                    })),
                  },
                ],
              }}
            />
          }
        />
      )}

      <Modal
        visible={mapDoc !== null}
        onDismiss={() => setMapDoc(null)}
        header={text.t(messages.mappingTitle)}
        footer={
          <Box float="right">
            <Button variant="primary" onClick={() => setMapDoc(null)}>
              {text.t(messages.mappingClose)}
            </Button>
          </Box>
        }
      >
        <SpaceBetween size="s">
          <Alert type="warning">{text.t(messages.mappingWarning)}</Alert>
          {mapError !== null && <Alert type="error">{errorText(text, mapError)}</Alert>}
          {mapLoading ? (
            <Spinner />
          ) : (
            <Table
              variant="embedded"
              items={mapRows}
              empty={<Box textAlign="center">{text.t(messages.mappingEmpty)}</Box>}
              columnDefinitions={[
                { id: 'original', header: text.t(messages.mappingColumnOriginal), cell: (m) => m.original },
                { id: 'synthetic', header: text.t(messages.mappingColumnSynthetic), cell: (m) => m.synthetic },
              ]}
            />
          )}
        </SpaceBetween>
      </Modal>
    </Container>
  );
};

export default RedactionReportView;
