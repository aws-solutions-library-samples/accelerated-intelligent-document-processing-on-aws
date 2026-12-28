// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// A document's History report, read from its durable history (listDocumentHistory): the
// Timeline of every event across runs and review cycles, the Field Edits of all its
// sections, and its Review Results (the latest and the earlier ones, with their notes).
// Each tab reads its own list, the first time it is opened, a page at a time with Load
// more; the loaded rows are paged in the table. Shown in the History dialog of the edit
// page and of the document's page (Reports › History).
import React, { useState } from 'react';
import { Alert, Box, Button, Pagination, SpaceBetween, Table, Tabs } from '@cloudscape-design/components';
import type { TableProps } from '@cloudscape-design/components';
import useLocaleCollection from '../../hooks/use-locale-collection';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';

import { describeApiError } from '../../hooks/utils/graphql-error';
import { useFormatters } from '../../i18n/format';
import { formatDateTime } from '../../utils/date-time';
import { usePaginationLabels } from '../common/labels';
import ListRestartAlert from '../common/ListRestartAlert';
import TruncatedText from '../common/TruncatedText';
import FieldEditsTable, { type FieldEditRow } from '../edit-screen/FieldEditsTable';
import { ReviewResultsTable } from '../review-queues/ReviewHistoryModal';
import type { DocumentHistoryEntry } from './history-api';
import { historyDetailLines, historyFieldEditRows, historyNote, historyReviewResult, historyRunOrCycle } from './history-details';
import { eventLabel } from './history-event-labels';
import { useDocumentHistory, type DocumentHistoryList } from './use-document-history';

const messages = defineMessages<{
  tabTimeline: NoMessageValues;
  tabFieldEdits: NoMessageValues;
  tabReviewResults: NoMessageValues;
  columnTime: NoMessageValues;
  columnEvent: NoMessageValues;
  columnBy: NoMessageValues;
  columnDetails: NoMessageValues;
  columnRunOrCycle: NoMessageValues;
  legacy: NoMessageValues;
  loading: NoMessageValues;
  emptyTimeline: NoMessageValues;
  emptyFieldEdits: NoMessageValues;
  emptyReviewResults: NoMessageValues;
  loadAction: NoMessageValues;
  loadMore: NoMessageValues;
}>({
  tabTimeline: {
    id: 'documentHistory.tab.timeline',
    defaultMessage: 'Timeline',
    description:
      "Tab of a document's History dialog that lists everything that happened to the document, newest first: uploads, processing runs, reviews and edits.",
  },
  tabFieldEdits: {
    id: 'editScreen.history.tab.fieldEdits',
    defaultMessage: 'Field Edits',
    description: "Tab of the edit page's History dialog that lists every saved change to the open section's fields.",
  },
  tabReviewResults: {
    id: 'documentHistory.tab.reviewResults',
    defaultMessage: 'Review Results',
    description:
      "Tab of a document's History dialog that lists how each review of the document ended, the latest and the earlier ones, with their notes.",
  },
  columnTime: {
    id: 'documentHistory.timeline.column.time',
    defaultMessage: 'Time',
    description: "Column header of the Timeline in a document's History: when the event happened.",
  },
  columnEvent: {
    id: 'documentHistory.timeline.column.event',
    defaultMessage: 'Event',
    description: "Column header of the Timeline in a document's History: what happened, such as Uploaded or Completed.",
  },
  columnBy: {
    id: 'documentHistory.timeline.column.by',
    defaultMessage: 'By',
    description: "Column header of the Timeline in a document's History: who did it (an e-mail address), when someone did.",
  },
  columnDetails: {
    id: 'documentHistory.timeline.column.details',
    defaultMessage: 'Details',
    description:
      "Column header of the Timeline in a document's History: what the event recorded, such as the queue, the reason and the note.",
  },
  columnRunOrCycle: {
    id: 'documentHistory.timeline.column.runOrCycle',
    defaultMessage: 'Run or cycle',
    description:
      "Column header of the Timeline in a document's History: the id of the processing run, or of the review cycle (one stay in a review queue), the event belongs to.",
  },
  legacy: {
    id: 'documentHistory.timeline.legacy',
    defaultMessage: 'From the earlier review records',
    description:
      "Shown under an event in a document's History that was read from the review records kept before the document history existed, not from the history itself.",
  },
  loading: {
    id: 'documentHistory.loading',
    defaultMessage: 'Loading the history',
    description: "Shown in a document's History dialog while its history is loading.",
  },
  emptyTimeline: {
    id: 'documentHistory.empty.timeline',
    defaultMessage: 'No history yet. Uploads, processing runs, reviews and edits of this document are listed here as they happen.',
    description: "Shown in the Timeline of a document's History when nothing has been recorded for the document.",
  },
  emptyFieldEdits: {
    id: 'documentHistory.empty.fieldEdits',
    defaultMessage: 'No history yet. Saved changes to the field values of any section are listed here.',
    description: "Shown in the Field Edits tab of a document's History when no field of the document has been edited.",
  },
  emptyReviewResults: {
    id: 'documentHistory.empty.reviewResults',
    defaultMessage: 'No history yet. When a review of this document ends, its result is listed here.',
    description: "Shown in the Review Results tab of a document's History when no review of the document has ended.",
  },
  loadAction: {
    id: 'documentHistory.loadAction',
    defaultMessage: "load the document's history",
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when a document\'s history cannot be loaded.',
  },
  loadMore: {
    id: 'documentHistory.loadMore',
    defaultMessage: 'Load more',
    description: "Button under a table of a document's History that loads the next page of its history.",
  },
});

/** Rows per page of each table. */
const PAGE_SIZE = 20;

/** Every tab shares one height, so switching tabs doesn't resize the dialog. */
const TAB_HEIGHT = '420px';
export const tabBody = (content: React.ReactNode): React.ReactNode => <div style={{ height: TAB_HEIGHT, overflow: 'auto' }}>{content}</div>;

type TabId = 'timeline' | 'fields' | 'results';

type TableState = Pick<TableProps, 'loading' | 'loadingText' | 'empty' | 'pagination' | 'footer'>;

/** The loaded rows paged in the table, with the list's loading, empty and Load more states. */
const usePagedRows = <T,>(
  list: DocumentHistoryList,
  rows: readonly T[],
  empty: TypedMessageDescriptor<NoMessageValues>,
): { items: readonly T[]; tableState: TableState } => {
  const intl = useIntl();
  const paginationLabels = usePaginationLabels();
  const { items, paginationProps } = useLocaleCollection([...rows], { pagination: { pageSize: PAGE_SIZE } });
  let footer: React.ReactNode;
  if (list.hasMore) {
    footer = (
      <Box textAlign="center">
        <Button loading={list.loadingMore} onClick={() => void list.loadMore()}>
          <FormattedMessage {...messages.loadMore} />
        </Button>
      </Box>
    );
  } else if (list.tokenRefused) {
    // Where Load more was, so the explanation appears where the user clicked.
    footer = <ListRestartAlert onRestart={() => void list.restart()} restarting={list.restarting} />;
  }
  return {
    items,
    tableState: {
      loading: list.loading,
      loadingText: intl.formatMessage(messages.loading),
      // A failed first read is an error, not an empty history.
      empty: list.error ? undefined : (
        <Box color="text-body-secondary">
          <FormattedMessage {...empty} />
        </Box>
      ),
      pagination: rows.length > PAGE_SIZE ? <Pagination {...paginationProps} ariaLabels={paginationLabels} /> : undefined,
      footer,
    },
  };
};

const ListError = ({ list }: { list: DocumentHistoryList }): React.JSX.Element | null => {
  const intl = useIntl();
  if (!list.error) return null;
  return <Alert type="error">{describeApiError(list.error, messages.loadAction, intl)}</Alert>;
};

const TimelineTab = ({ list }: { list: DocumentHistoryList }): React.JSX.Element => {
  const intl = useIntl();
  const { locale } = useFormatters();
  const { items, tableState } = usePagedRows(list, list.entries, messages.emptyTimeline);
  return (
    <SpaceBetween size="s">
      <ListError list={list} />
      <Table<DocumentHistoryEntry>
        variant="embedded"
        wrapLines
        items={[...items]}
        trackBy="id"
        columnDefinitions={[
          { id: 'at', header: intl.formatMessage(messages.columnTime), cell: (entry) => formatDateTime(entry.at, locale) },
          {
            id: 'event',
            header: intl.formatMessage(messages.columnEvent),
            cell: (entry) => (
              <Box>
                {eventLabel(entry.event, intl)}
                {entry.legacy && (
                  <Box variant="small" color="text-body-secondary">
                    <FormattedMessage {...messages.legacy} />
                  </Box>
                )}
              </Box>
            ),
          },
          { id: 'actor', header: intl.formatMessage(messages.columnBy), cell: (entry) => entry.actor || '-' },
          {
            id: 'details',
            header: intl.formatMessage(messages.columnDetails),
            cell: (entry) => {
              const lines = historyDetailLines(intl, entry);
              const note = historyNote(entry);
              if (lines.length === 0 && !note) return '-';
              return (
                <Box>
                  {lines.map((line) => (
                    <div key={line}>{line}</div>
                  ))}
                  {note && (
                    <Box variant="small" color="text-body-secondary">
                      <TruncatedText>{note}</TruncatedText>
                    </Box>
                  )}
                </Box>
              );
            },
          },
          { id: 'run', header: intl.formatMessage(messages.columnRunOrCycle), cell: (entry) => historyRunOrCycle(entry) ?? '-' },
        ]}
        {...tableState}
      />
    </SpaceBetween>
  );
};

const FieldEditsTab = ({ list }: { list: DocumentHistoryList }): React.JSX.Element => {
  const rows: FieldEditRow[] = historyFieldEditRows(list.entries);
  const { items, tableState } = usePagedRows(list, rows, messages.emptyFieldEdits);
  return (
    <SpaceBetween size="s">
      <ListError list={list} />
      <FieldEditsTable rows={items} tableState={tableState} />
    </SpaceBetween>
  );
};

const ReviewResultsTab = ({ list }: { list: DocumentHistoryList }): React.JSX.Element => {
  const results = list.entries.map(historyReviewResult).filter((r) => r !== null);
  const { items, tableState } = usePagedRows(list, results, messages.emptyReviewResults);
  return (
    <SpaceBetween size="s">
      <ListError list={list} />
      <ReviewResultsTable results={items} tableState={tableState} />
    </SpaceBetween>
  );
};

const DocumentHistoryReport = ({ objectKey }: { objectKey: string }): React.JSX.Element => {
  const intl = useIntl();
  const [active, setActive] = useState<TabId>('timeline');
  // A tab's list is read the first time the tab opens, and kept while the dialog is open.
  const [opened, setOpened] = useState<ReadonlySet<TabId>>(() => new Set<TabId>(['timeline']));
  const timeline = useDocumentHistory(objectKey, 'ALL', opened.has('timeline'));
  const fieldEdits = useDocumentHistory(objectKey, 'FIELD_EDITS', opened.has('fields'));
  const reviewResults = useDocumentHistory(objectKey, 'REVIEW_RESULTS', opened.has('results'));

  const onChange = (id: TabId) => {
    setActive(id);
    setOpened((prev) => (prev.has(id) ? prev : new Set([...prev, id])));
  };

  return (
    <Tabs
      activeTabId={active}
      onChange={({ detail }) => onChange(detail.activeTabId as TabId)}
      tabs={[
        { id: 'timeline', label: intl.formatMessage(messages.tabTimeline), content: tabBody(<TimelineTab list={timeline} />) },
        { id: 'fields', label: intl.formatMessage(messages.tabFieldEdits), content: tabBody(<FieldEditsTab list={fieldEdits} />) },
        {
          id: 'results',
          label: intl.formatMessage(messages.tabReviewResults),
          content: tabBody(<ReviewResultsTab list={reviewResults} />),
        },
      ]}
    />
  );
};

export default DocumentHistoryReport;
