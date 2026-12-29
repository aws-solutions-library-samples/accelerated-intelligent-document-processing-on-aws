// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  CollectionPreferences,
  Header,
  Link,
  Modal,
  Pagination,
  Select,
  SpaceBetween,
  StatusIndicator,
  Table,
  TextFilter,
} from '@cloudscape-design/components';
import type { CollectionPreferencesProps } from '@cloudscape-design/components';
import { useCollection } from '@cloudscape-design/collection-hooks';

import type { ApiClient } from './api';
import type { ClaimRow } from './types';
import ClaimDetail from './ClaimDetail';
import { STATUS_META } from './statusMeta';
import {
  errorText,
  defineMessages,
  type MessageDescriptor,
  type NoMessageValues,
  type TagFunction,
  type Text,
} from './i18n.generated';
import { messages as common } from './commonMessages';

const messages = defineMessages<{
  statusAll: NoMessageValues;
  windowAllTime: NoMessageValues;
  windowLast24Hours: NoMessageValues;
  windowLast7Days: NoMessageValues;
  windowLast28Days: NoMessageValues;
  counterSelected: { readonly selected: string | number; readonly total: string | number };
  emptyTitle: NoMessageValues;
  emptyBody: { readonly profile: string | number; readonly fileName: string | number; readonly code: TagFunction };
  noMatches: NoMessageValues;
  clearFilter: NoMessageValues;
  selectionGroupLabel: NoMessageValues;
  selectedClaims: { readonly count: number };
  selectClaim: { readonly documentId: string | number };
  filterAriaLabel: NoMessageValues;
  filterPlaceholder: NoMessageValues;
  matches: { readonly count: number };
  tableHeader: NoMessageValues;
  tableLoading: NoMessageValues;
  refresh: NoMessageValues;
  delete: NoMessageValues;
  prefsTitle: NoMessageValues;
  prefsConfirm: NoMessageValues;
  cancel: NoMessageValues;
  prefsPageSize: NoMessageValues;
  prefsPageSizeOption: { readonly count: number };
  prefsWrapLines: NoMessageValues;
  prefsWrapLinesDescription: NoMessageValues;
  prefsVisibleColumns: NoMessageValues;
  prefsClaimProperties: NoMessageValues;
  deleteHeader: NoMessageValues;
  deleteQuestion: { readonly count: number; readonly b: TagFunction };
  deleteNote: NoMessageValues;
  deleteFailed: { readonly failures: string | number };
}>({
  statusAll: {
    id: 'extensions.sampleHealthInsuranceReview.status.all',
    defaultMessage: 'All statuses',
    description: 'Option of the status filter list above the table of claims: show the claims whatever their status.',
  },
  windowAllTime: {
    id: 'extensions.sampleHealthInsuranceReview.window.allTime',
    defaultMessage: 'All time',
    description: 'Option of the period filter list above the table of claims: claims of any date.',
  },
  windowLast24Hours: {
    id: 'extensions.sampleHealthInsuranceReview.window.last24Hours',
    defaultMessage: 'Last 24 hours',
    description: 'Option of the period filter list above the table of claims: claims updated in the last 24 hours.',
  },
  windowLast7Days: {
    id: 'extensions.sampleHealthInsuranceReview.window.last7Days',
    defaultMessage: 'Last 7 days',
    description: 'Option of the period filter list above the table of claims: claims updated in the last 7 days.',
  },
  windowLast28Days: {
    id: 'extensions.sampleHealthInsuranceReview.window.last28Days',
    defaultMessage: 'Last 28 days',
    description: 'Option of the period filter list above the table of claims: claims updated in the last 28 days.',
  },
  counterSelected: {
    id: 'extensions.sampleHealthInsuranceReview.table.counterSelected',
    defaultMessage: '({selected}/{total})',
    description: 'Counter next to the title of the table of claims when some claims are selected: {selected} is the number of selected claims and {total} the number of claims, such as (2/40). Keep the parentheses and the slash.',
  },
  emptyTitle: {
    id: 'extensions.sampleHealthInsuranceReview.table.emptyTitle',
    defaultMessage: 'No claims processed yet',
    description: 'Title of the empty state of the table of claims, shown when the dashboard holds no claim.',
  },
  emptyBody: {
    id: 'extensions.sampleHealthInsuranceReview.table.emptyBody',
    defaultMessage: 'Activate the <code>{profile}</code> configuration profile, then upload a prior authorization packet of your own to the input bucket. Give the file a name that the policy classes of the profile match, for example <code>{fileName}</code>. After rule validation runs, the postRuleValidation hook records the claim here.',
    description: 'Explanation in the empty state of the table of claims. {profile} is the name of a configuration profile and {fileName} an example file name: both are shown as code and must not be translated or changed. postRuleValidation is the name of a hook: keep it as written. The tags <code> and </code> wrap the code text: keep them around the arguments. A configuration profile is a named version of the settings in the web UI. The input bucket is the storage location where documents are uploaded.',
  },
  noMatches: {
    id: 'extensions.sampleHealthInsuranceReview.table.noMatches',
    defaultMessage: 'No matches',
    description: 'Title of the state of the table of claims when the text typed in the filter box matches no claim.',
  },
  clearFilter: {
    id: 'extensions.sampleHealthInsuranceReview.table.clearFilter',
    defaultMessage: 'Clear filter',
    description: 'Button in the no-matches state of the table of claims that clears the text in the filter box.',
  },
  selectionGroupLabel: {
    id: 'extensions.sampleHealthInsuranceReview.table.selectionGroupLabel',
    defaultMessage: 'Claims selection',
    description: 'Accessible label (read by a screen reader) of the group of selection checkboxes of the table of claims.',
  },
  selectedClaims: {
    id: 'extensions.sampleHealthInsuranceReview.table.selectedClaims',
    defaultMessage: '{count, plural, one {# claim selected} other {# claims selected}}',
    description: 'Accessible label (read by a screen reader) of the checkbox that selects all the claims of the table: {count} is the number of claims selected, such as 3.',
  },
  selectClaim: {
    id: 'extensions.sampleHealthInsuranceReview.table.selectClaim',
    defaultMessage: 'Select {documentId}',
    description: 'Accessible label (read by a screen reader) of the checkbox of one claim of the table. {documentId} is the name of the claim document, such as prior_auth_packet.pdf: keep it as it is.',
  },
  filterAriaLabel: {
    id: 'extensions.sampleHealthInsuranceReview.table.filterAriaLabel',
    defaultMessage: 'Filter claims',
    description: 'Accessible label (read by a screen reader) of the filter box above the table of claims.',
  },
  filterPlaceholder: {
    id: 'extensions.sampleHealthInsuranceReview.table.filterPlaceholder',
    defaultMessage: 'Find claims',
    description: 'Placeholder text of the filter box above the table of claims.',
  },
  matches: {
    id: 'extensions.sampleHealthInsuranceReview.table.matches',
    defaultMessage: '{count, plural, one {# match} other {# matches}}',
    description: 'Text next to the filter box above the table of claims, shown while a filter is typed: {count} is the number of claims that match, such as 3.',
  },
  tableHeader: {
    id: 'extensions.sampleHealthInsuranceReview.table.header',
    defaultMessage: 'Processed claims',
    description: 'Title of the table of claims on the Claims Dashboard tab.',
  },
  tableLoading: {
    id: 'extensions.sampleHealthInsuranceReview.table.loading',
    defaultMessage: 'Loading claims…',
    description: 'Text shown in the table of claims while the claims are loading.',
  },
  refresh: {
    id: 'extensions.sampleHealthInsuranceReview.table.refresh',
    defaultMessage: 'Refresh',
    description: 'Button above the table of claims that loads the claims again.',
  },
  delete: {
    id: 'extensions.sampleHealthInsuranceReview.table.delete',
    defaultMessage: 'Delete',
    description: 'Button above the table of claims that deletes the selected claims (it opens a confirmation), and the button that confirms in that dialog.',
  },
  prefsTitle: {
    id: 'extensions.sampleHealthInsuranceReview.prefs.title',
    defaultMessage: 'Preferences',
    description: 'Title of the preferences dialog of the table of claims, and of the button that opens it.',
  },
  prefsConfirm: {
    id: 'extensions.sampleHealthInsuranceReview.prefs.confirm',
    defaultMessage: 'Confirm',
    description: 'Button of the preferences dialog of the table of claims that saves the choices.',
  },
  cancel: {
    id: 'extensions.sampleHealthInsuranceReview.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the preferences dialog or the delete-claims dialog without making a change.',
  },
  prefsPageSize: {
    id: 'extensions.sampleHealthInsuranceReview.prefs.pageSize',
    defaultMessage: 'Page size',
    description: 'Title of the group of options, in the preferences dialog of the table of claims, that sets how many claims are shown on a page.',
  },
  prefsPageSizeOption: {
    id: 'extensions.sampleHealthInsuranceReview.prefs.pageSizeOption',
    defaultMessage: '{count, plural, one {# claim} other {# claims}}',
    description: 'Option of the page size choice in the preferences dialog of the table of claims: {count} is the number of claims on a page, such as 25.',
  },
  prefsWrapLines: {
    id: 'extensions.sampleHealthInsuranceReview.prefs.wrapLines',
    defaultMessage: 'Wrap lines',
    description: 'Label of a toggle in the preferences dialog of the table of claims.',
  },
  prefsWrapLinesDescription: {
    id: 'extensions.sampleHealthInsuranceReview.prefs.wrapLinesDescription',
    defaultMessage: 'Wrap long cell text onto multiple lines',
    description: 'Description of the Wrap lines toggle in the preferences dialog of the table of claims.',
  },
  prefsVisibleColumns: {
    id: 'extensions.sampleHealthInsuranceReview.prefs.visibleColumns',
    defaultMessage: 'Select visible columns',
    description: 'Title of the list of columns to show, in the preferences dialog of the table of claims.',
  },
  prefsClaimProperties: {
    id: 'extensions.sampleHealthInsuranceReview.prefs.claimProperties',
    defaultMessage: 'Claim properties',
    description: 'Title of the group of columns in the list of visible columns of the preferences dialog of the table of claims.',
  },
  deleteHeader: {
    id: 'extensions.sampleHealthInsuranceReview.delete.header',
    defaultMessage: 'Delete claims',
    description: 'Title of the dialog that asks the user to confirm the deletion of the selected claims.',
  },
  deleteQuestion: {
    id: 'extensions.sampleHealthInsuranceReview.delete.question',
    defaultMessage: 'Delete {count, plural, one {<b># claim</b>} other {<b># claims</b>}} from the dashboard?',
    description: 'Question at the top of the delete-claims dialog. {count} is the number of selected claims, such as 3. The tags <b> and </b> make the count and the noun bold: keep them around them, inside each plural option.',
  },
  deleteNote: {
    id: 'extensions.sampleHealthInsuranceReview.delete.note',
    defaultMessage: 'This removes only the claim record from this dashboard — the document and its rule-validation outputs are untouched, and reprocessing the document recreates the claim. Requires the Admin or Author role.',
    description: 'Note in the delete-claims dialog. Admin and Author are the names of user roles: use the names the web UI shows for them. The rule-validation outputs are the results of the rule validation on the document.',
  },
  deleteFailed: {
    id: 'extensions.sampleHealthInsuranceReview.delete.failed',
    defaultMessage: 'Failed to delete: {failures}',
    description: 'Error shown above the table of claims when some claims could not be deleted. {failures} is the list of the claims that failed, each as a document name, a colon and the reason, separated by semicolons: keep it as it is.',
  },
});

// Values and message descriptors only: the labels are worded from `text` at render.
const STATUS_OPTIONS: Array<{ label: MessageDescriptor<NoMessageValues>; value: string }> = [
  { label: messages.statusAll, value: '' },
  { label: STATUS_META.CLEAN_CLAIM.label, value: 'CLEAN_CLAIM' },
  { label: STATUS_META.REVIEW_REQUIRED.label, value: 'REVIEW_REQUIRED' },
  { label: STATUS_META.INSUFFICIENT_DOCUMENTATION.label, value: 'INSUFFICIENT_DOCUMENTATION' },
];

const WINDOW_OPTIONS: Array<{ label: MessageDescriptor<NoMessageValues>; value: string }> = [
  { label: messages.windowAllTime, value: '' },
  { label: messages.windowLast24Hours, value: '24h' },
  { label: messages.windowLast7Days, value: '7d' },
  { label: messages.windowLast28Days, value: '28d' },
];

// Mirrors the Document List table conventions: id/header pairs drive both the
// column definitions and the visible-content preference options.
const COLUMN_LABELS = {
  documentId: common.columnDocument,
  status: common.columnStatus,
  counts: common.columnCounts,
  totalRules: common.columnTotalRules,
  policyTypes: common.columnPolicyTypes,
  updatedAt: common.columnUpdated,
};

const PAGE_SIZES = [10, 25, 50];

// A header that wraps when its column is narrower than its text; table headers do not wrap on their own.
const WRAPPING_HEADER: React.CSSProperties = { whiteSpace: 'normal' };

const DEFAULT_PREFERENCES: CollectionPreferencesProps.Preferences = {
  pageSize: 25,
  wrapLines: false,
  visibleContent: ['status', 'counts', 'totalRules', 'policyTypes', 'updatedAt'],
};

interface ClaimsDashboardViewProps {
  api: ApiClient;
  enabled: boolean;
  text: Text;
}

const ClaimsDashboardView: React.FC<ClaimsDashboardViewProps> = ({ api, enabled, text }) => {
  const [claims, setClaims] = useState<ClaimRow[]>([]);
  const [statusFilter, setStatusFilter] = useState('');
  const [windowFilter, setWindowFilter] = useState('');
  // What went wrong, kept as the caught errors: they are worded at render.
  const [error, setError] = useState<
    | { thrown: unknown }
    | { failures: Array<{ documentId: string; thrown: unknown }> }
    | null
  >(null);
  const [loading, setLoading] = useState(false);
  const [selectedDocId, setSelectedDocId] = useState<string | null>(null);
  const [preferences, setPreferences] =
    useState<CollectionPreferencesProps.Preferences>(DEFAULT_PREFERENCES);
  const [deleteModalVisible, setDeleteModalVisible] = useState(false);
  const [deleteLoading, setDeleteLoading] = useState(false);

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const resp = await api.listClaims({
        status: statusFilter || undefined,
        window: windowFilter || undefined,
      });
      setClaims(resp.claims);
    } catch (e) {
      setError({ thrown: e });
    } finally {
      setLoading(false);
    }
  }, [api, statusFilter, windowFilter]);

  useEffect(() => {
    if (enabled) refresh();
  }, [refresh, enabled]);

  const emptyState = (
    <Box textAlign="center" padding="l">
      <SpaceBetween size="s">
        <b>{text.t(messages.emptyTitle)}</b>
        <Box variant="small">
          {React.Children.toArray(
            text.rich(messages.emptyBody, {
              profile: 'sample-health-insurance-review',
              fileName: 'prior_auth_packet.pdf',
              code: (chunks, key) => <code key={key}>{chunks}</code>,
            }),
          )}
        </Box>
      </SpaceBetween>
    </Box>
  );

  const {
    items,
    actions,
    filteredItemsCount,
    collectionProps,
    filterProps,
    paginationProps,
  } = useCollection(claims, {
    filtering: {
      empty: emptyState,
      noMatch: (
        <Box textAlign="center" padding="l">
          <SpaceBetween size="s">
            <b>{text.t(messages.noMatches)}</b>
            <Button onClick={() => actions.setFiltering('')}>{text.t(messages.clearFilter)}</Button>
          </SpaceBetween>
        </Box>
      ),
      // Match on document id, status, and policy types.
      filteringFunction: (item, filteringText) => {
        const t = filteringText.toLowerCase();
        return (
          item.documentId.toLowerCase().includes(t) ||
          (item.status || '').toLowerCase().includes(t) ||
          (item.policyTypes || []).join(',').toLowerCase().includes(t)
        );
      },
    },
    pagination: { pageSize: preferences.pageSize },
    sorting: {
      defaultState: {
        sortingColumn: { sortingField: 'updatedAt' },
        isDescending: true,
      },
    },
    selection: { keepSelection: false, trackBy: 'documentId' },
  });

  const selectedItems = (collectionProps.selectedItems ?? []) as ClaimRow[];

  const handleDeleteConfirm = async () => {
    setDeleteLoading(true);
    setError(null);
    const failures: Array<{ documentId: string; thrown: unknown }> = [];
    for (const item of selectedItems) {
      try {
        await api.deleteClaim(item.documentId);
      } catch (e) {
        failures.push({ documentId: item.documentId, thrown: e });
      }
    }
    setDeleteLoading(false);
    setDeleteModalVisible(false);
    actions.setSelectedItems([]);
    if (failures.length) {
      setError({ failures });
    }
    await refresh();
  };

  const columnDefinitions = useMemo(
    () => [
      {
        id: 'documentId',
        header: text.t(common.columnDocument),
        cell: (c: ClaimRow) => (
          <Link onFollow={() => setSelectedDocId(c.documentId)}>
            {c.documentId}
          </Link>
        ),
        sortingField: 'documentId',
        width: 320,
        minWidth: 180,
      },
      {
        id: 'status',
        header: text.t(common.columnStatus),
        cell: (c: ClaimRow) => {
          const meta = STATUS_META[c.status];
          return (
            <StatusIndicator type={meta?.indicator ?? 'info'}>
              {meta ? text.t(meta.label) : c.status}
            </StatusIndicator>
          );
        },
        sortingField: 'status',
        // « Documentation insuffisante » with its icon is 220 px; 250 leaves it 229.
        width: 250,
        minWidth: 140,
      },
      {
        id: 'counts',
        // « Conformes / Non conformes / Introuvables » is wider than the 150 px a 190 px column leaves, so it wraps.
        header: <span style={WRAPPING_HEADER}>{text.t(common.columnCounts)}</span>,
        cell: (c: ClaimRow) =>
          text.t(common.countsValue, {
            pass: text.number(c.passCount),
            fail: text.number(c.failCount),
            notFound: text.number(c.notFoundCount),
          }),
        width: 190,
        minWidth: 120,
      },
      {
        id: 'totalRules',
        header: <span style={WRAPPING_HEADER}>{text.t(common.columnTotalRules)}</span>,
        cell: (c: ClaimRow) =>
          c.totalRules === undefined || c.totalRules === null ? '—' : text.number(c.totalRules),
        sortingField: 'totalRules',
        // « Total des règles » (109 px) wraps onto two lines in the 84 px a 140 px column leaves
        // beside its sort arrow; « Total rules » (74 px) fits on one.
        width: 140,
        minWidth: 90,
      },
      {
        id: 'policyTypes',
        header: text.t(common.columnPolicyTypes),
        cell: (c: ClaimRow) => (c.policyTypes || []).join(', ') || '—',
        width: 280,
        minWidth: 140,
      },
      {
        id: 'updatedAt',
        header: text.t(common.columnUpdated),
        cell: (c: ClaimRow) =>
          c.updatedAt ? text.date(c.updatedAt) : '—',
        sortingField: 'updatedAt',
        // A French date and time (« 2026-12-29 02 h 15 min 00 s ») is 202 px; 230 leaves it 209.
        width: 230,
        minWidth: 140,
      },
    ],
    [text],
  );

  const statusOptions = useMemo(
    () => STATUS_OPTIONS.map((o) => ({ value: o.value, label: text.t(o.label) })),
    [text],
  );
  const windowOptions = useMemo(
    () => WINDOW_OPTIONS.map((o) => ({ value: o.value, label: text.t(o.label) })),
    [text],
  );
  const visibleContentOptions = useMemo<
    CollectionPreferencesProps.VisibleContentOptionsGroup[]
  >(
    () => [
      {
        label: text.t(messages.prefsClaimProperties),
        options: [
          { id: 'documentId', label: text.t(COLUMN_LABELS.documentId), editable: false },
          { id: 'status', label: text.t(COLUMN_LABELS.status) },
          { id: 'counts', label: text.t(COLUMN_LABELS.counts) },
          { id: 'totalRules', label: text.t(COLUMN_LABELS.totalRules) },
          { id: 'policyTypes', label: text.t(COLUMN_LABELS.policyTypes) },
          { id: 'updatedAt', label: text.t(COLUMN_LABELS.updatedAt) },
        ],
      },
    ],
    [text],
  );
  const pageSizeOptions = useMemo(
    () => PAGE_SIZES.map((value) => ({ value, label: text.t(messages.prefsPageSizeOption, { count: value }) })),
    [text],
  );

  if (selectedDocId) {
    return (
      <ClaimDetail
        api={api}
        docId={selectedDocId}
        text={text}
        onBack={() => setSelectedDocId(null)}
      />
    );
  }

  return (
    <SpaceBetween size="l">
      {error && (
        <Alert type="error">
          {'failures' in error
            ? text.t(messages.deleteFailed, {
                failures: error.failures
                  .map((f) => `${f.documentId}: ${errorText(text, f.thrown)}`)
                  .join('; '),
              })
            : errorText(text, error.thrown)}
        </Alert>
      )}
      <Table<ClaimRow>
        {...collectionProps}
        items={items}
        loading={loading}
        loadingText={text.t(messages.tableLoading)}
        columnDefinitions={columnDefinitions}
        trackBy="documentId"
        selectionType="multi"
        resizableColumns
        wrapLines={preferences.wrapLines}
        visibleColumns={['documentId', ...(preferences.visibleContent ?? [])]}
        ariaLabels={{
          selectionGroupLabel: text.t(messages.selectionGroupLabel),
          allItemsSelectionLabel: ({ selectedItems: sel }) =>
            text.t(messages.selectedClaims, { count: sel.length }),
          itemSelectionLabel: (_data, row) => text.t(messages.selectClaim, { documentId: row.documentId }),
        }}
        header={
          <Header
            counter={
              selectedItems.length
                ? text.t(messages.counterSelected, {
                    selected: text.number(selectedItems.length),
                    total: text.number(claims.length),
                  })
                : text.t(common.counter, { total: text.number(claims.length) })
            }
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <Select
                  selectedOption={
                    statusOptions.find((o) => o.value === statusFilter) ??
                    statusOptions[0]
                  }
                  onChange={({ detail }) =>
                    setStatusFilter(detail.selectedOption.value ?? '')
                  }
                  options={statusOptions}
                />
                <Select
                  selectedOption={
                    windowOptions.find((o) => o.value === windowFilter) ??
                    windowOptions[0]
                  }
                  onChange={({ detail }) =>
                    setWindowFilter(detail.selectedOption.value ?? '')
                  }
                  options={windowOptions}
                />
                <Button iconName="refresh" onClick={refresh} loading={loading}>
                  {text.t(messages.refresh)}
                </Button>
                <Button
                  disabled={selectedItems.length === 0}
                  onClick={() => setDeleteModalVisible(true)}
                >
                  {text.t(messages.delete)}
                </Button>
              </SpaceBetween>
            }
          >
            {text.t(messages.tableHeader)}
          </Header>
        }
        filter={
          <TextFilter
            {...filterProps}
            filteringAriaLabel={text.t(messages.filterAriaLabel)}
            filteringPlaceholder={text.t(messages.filterPlaceholder)}
            countText={text.t(messages.matches, { count: filteredItemsCount ?? 0 })}
          />
        }
        pagination={<Pagination {...paginationProps} />}
        preferences={
          <CollectionPreferences
            title={text.t(messages.prefsTitle)}
            confirmLabel={text.t(messages.prefsConfirm)}
            cancelLabel={text.t(messages.cancel)}
            preferences={preferences}
            onConfirm={({ detail }) => setPreferences(detail)}
            pageSizePreference={{
              title: text.t(messages.prefsPageSize),
              options: pageSizeOptions,
            }}
            wrapLinesPreference={{
              label: text.t(messages.prefsWrapLines),
              description: text.t(messages.prefsWrapLinesDescription),
            }}
            visibleContentPreference={{
              title: text.t(messages.prefsVisibleColumns),
              options: visibleContentOptions,
            }}
          />
        }
      />

      <Modal
        visible={deleteModalVisible}
        onDismiss={() => setDeleteModalVisible(false)}
        header={text.t(messages.deleteHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button
                variant="link"
                onClick={() => setDeleteModalVisible(false)}
                disabled={deleteLoading}
              >
                {text.t(messages.cancel)}
              </Button>
              <Button
                variant="primary"
                onClick={handleDeleteConfirm}
                loading={deleteLoading}
              >
                {text.t(messages.delete)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="s">
          <Box>
            {React.Children.toArray(
              text.rich(messages.deleteQuestion, {
                count: selectedItems.length,
                b: (chunks, key) => <b key={key}>{chunks}</b>,
              }),
            )}
          </Box>
          <Box variant="small">
            {text.t(messages.deleteNote)}
          </Box>
          <ul>
            {selectedItems.map((i) => (
              <li key={i.documentId}>
                <code>{i.documentId}</code>
              </li>
            ))}
          </ul>
        </SpaceBetween>
      </Modal>
    </SpaceBetween>
  );
};

export default ClaimsDashboardView;
