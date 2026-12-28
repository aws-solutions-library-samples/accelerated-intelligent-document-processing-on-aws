// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useState, useEffect, useMemo } from 'react';
import {
  Alert,
  Table,
  Button,
  SpaceBetween,
  ButtonDropdown,
  Pagination,
  PropertyFilter,
  Flashbar,
  Badge,
  CollectionPreferences,
} from '@cloudscape-design/components';
import type { IconProps, TableProps } from '@cloudscape-design/components';
import { type PropertyFilterQuery } from '@cloudscape-design/collection-hooks';
import useLocaleCollection from '../../hooks/use-locale-collection';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { useSearchParams } from 'react-router';
import { generateClient } from '../../api/client-shim';
import { getTestRuns, deleteTests, abortTestRuns } from '../../graphql/generated';
import { getErrorMessage } from '../../utils/errorUtils';
import { extractGraphQLErrorMessage } from '../../hooks/utils/graphql-error';
import { abortSuccessMessages } from './abortResultMessages';
import DeleteTestModal from './DeleteTestModal';
import AbortTestModal from './AbortTestModal';
import DateRangeModal from '../common/DateRangeModal';
import { usePaginationLabels } from '../common/labels';
import TestRunnerStatus from './TestRunnerStatus';
import TestRunStatusLabel, { useTestRunStatusLabel } from './TestRunStatusLabel';
import { TableEmptyState, TableHeader, TableNoMatchState } from '../common/table';
import useUserRole from '../../hooks/use-user-role';
import { CONFIGURATION_ROLES, opensPage } from '../../routes/page-roles';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import { formatConfigVersionLink, formatConfigVersionText } from './utils/configVersionUtils';
import { testRunsCsv } from './TestResultsList.export';
import { columnWidthsKey, dateTimeColumnWidth, headerWidth } from './headerWidths';
import { TEST_STUDIO_PATH } from '../../routes/constants';
import { useFormatters } from '../../i18n/format';
import { TEST_RUNS_CEILING } from './testRunsCeiling';
import SelectedRunsStrip from './SelectedRunsStrip';
import { PropertyFilterDateForm, usePropertyFilterI18nStrings, usePropertyFilterValuesLabel } from '../common/property-filter';
import {
  EMPTY_RUN_FILTER,
  RUN_FILTER_PARAM,
  parseRunFilter,
  runFilteringOptions,
  runFilteringProperties,
  serializeRunFilter,
  type RunFilterKey,
} from './runFilter';
import { compareByShownText } from '../../i18n/collate';
import { colorTextLinkDefault } from '@cloudscape-design/design-tokens';

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type GqlResult = { data: Record<string, any> };

const client = generateClient();

const timePeriodMessages = defineMessages<{
  hours2: NoMessageValues;
  hours4: NoMessageValues;
  hours8: NoMessageValues;
  day1: NoMessageValues;
  days2: NoMessageValues;
  week1: NoMessageValues;
  weeks2: NoMessageValues;
  days30: NoMessageValues;
  customRange: NoMessageValues;
}>({
  hours2: {
    id: 'testStudio.resultsList.load.hours2',
    defaultMessage: '2 hrs',
    description: 'Load menu option of the Test Studio list of test runs: the runs of the last 2 hours.',
  },
  hours4: {
    id: 'testStudio.resultsList.load.hours4',
    defaultMessage: '4 hrs',
    description: 'Load menu option of the Test Studio list of test runs: the runs of the last 4 hours.',
  },
  hours8: {
    id: 'testStudio.resultsList.load.hours8',
    defaultMessage: '8 hrs',
    description: 'Load menu option of the Test Studio list of test runs: the runs of the last 8 hours.',
  },
  day1: {
    id: 'testStudio.resultsList.load.day1',
    defaultMessage: '1 day',
    description: 'Load menu option of the Test Studio list of test runs: the runs of the last day.',
  },
  days2: {
    id: 'testStudio.resultsList.load.days2',
    defaultMessage: '2 days',
    description: 'Load menu option of the Test Studio list of test runs: the runs of the last 2 days.',
  },
  week1: {
    id: 'testStudio.resultsList.load.week1',
    defaultMessage: '1 week',
    description: 'Load menu option of the Test Studio list of test runs: the runs of the last week.',
  },
  weeks2: {
    id: 'testStudio.resultsList.load.weeks2',
    defaultMessage: '2 weeks',
    description: 'Load menu option of the Test Studio list of test runs: the runs of the last 2 weeks.',
  },
  days30: {
    id: 'testStudio.resultsList.load.days30',
    defaultMessage: '30 days',
    description: 'Load menu option of the Test Studio list of test runs: the runs of the last 30 days.',
  },
  customRange: {
    id: 'testStudio.resultsList.load.customRange',
    defaultMessage: 'Custom range...',
    description: 'Load menu option of the Test Studio list of test runs that opens the date range dialog.',
  },
});

const TIME_PERIOD_OPTIONS: { id: string; hours: number; message: (typeof timePeriodMessages)['hours2'] }[] = [
  { id: 'refresh-2h', hours: 2, message: timePeriodMessages.hours2 },
  { id: 'refresh-4h', hours: 4, message: timePeriodMessages.hours4 },
  { id: 'refresh-8h', hours: 8, message: timePeriodMessages.hours8 },
  { id: 'refresh-1d', hours: 24, message: timePeriodMessages.day1 },
  { id: 'refresh-2d', hours: 48, message: timePeriodMessages.days2 },
  { id: 'refresh-1w', hours: 168, message: timePeriodMessages.week1 },
  { id: 'refresh-2w', hours: 336, message: timePeriodMessages.weeks2 },
  { id: 'refresh-1m', hours: 720, message: timePeriodMessages.days30 },
  { id: 'custom-range', hours: -1, message: timePeriodMessages.customRange },
];

interface TestRunItem {
  testRunId: string;
  testSetName: string;
  status: string;
  isActive?: boolean;
  progress?: number;
  filesCount: number;
  createdAt: string;
  completedAt: string | null;
  context: string;
  configVersion?: string | null;
  /** Revision of that profile the run scored against, when one was pinned. */
  configRevision?: number | null;
  /** Test-set version pinned for scoring; null when the run scored current labels. */
  testSetVersion?: number | null;
  /** With current labels: the version an open annotation transition was heading toward. */
  testSetDraftVersion?: number | null;
}

interface ActiveTestRun {
  testRunId: string;
  testSetName: string;
  startTime: Date;
  filesCount?: number;
  context?: string;
  configVersion?: string;
}

interface DateRange {
  startDateTime: string;
  endDateTime: string;
}

interface TestResultsListProps {
  timePeriodHours: number;
  setTimePeriodHours: (hours: number) => void;
  selectedItems: TestRunItem[];
  setSelectedItems: (items: TestRunItem[]) => void;
  preSelectedTestRunId?: string | null;
  activeTestRuns?: ActiveTestRun[];
  onTestComplete: (testRunId: string) => void;
}

const TestRunIdCell = ({ item, onSelect }: { item: TestRunItem; onSelect: (testRunId: string) => void }): React.JSX.Element => (
  <button
    type="button"
    style={{
      cursor: 'pointer',
      color: colorTextLinkDefault,
      textDecoration: 'underline',
      overflow: 'hidden',
      textOverflow: 'ellipsis',
      whiteSpace: 'nowrap',
      display: 'block',
      maxWidth: '100%',
      background: 'none',
      border: 'none',
      padding: 0,
      font: 'inherit',
      textAlign: 'left',
    }}
    title={item.testRunId}
    onClick={() => onSelect(item.testRunId)}
  >
    {item.testRunId}
  </button>
);

const TextCell = ({ text }: { text: string }): React.JSX.Element => (
  <span
    style={{
      overflow: 'hidden',
      textOverflow: 'ellipsis',
      whiteSpace: 'nowrap',
      display: 'block',
      maxWidth: '100%',
    }}
    title={text}
  >
    {text}
  </span>
);

const TIME_PERIOD_STORAGE_KEY = 'testResultsTimePeriodHours';
const PREFERENCES_STORAGE_KEY = 'testResultsPreferences';

const PAGE_SIZE_OPTIONS = [10, 20, 50];

const DEFAULT_PAGE_SIZE = 10;

const messages = defineMessages<
  Record<`column.${RunFilterKey}`, NoMessageValues> & {
    ceilingReached: { readonly count: number };
    listIncomplete: NoMessageValues;
    filterAriaLabel: NoMessageValues;
    filterPlaceholder: NoMessageValues;
    filterConstraint: NoMessageValues;
    matchCount: { readonly shown: number; readonly total: number };
    emptyTitle: NoMessageValues;
    emptyBody: NoMessageValues;
    title: NoMessageValues;
    counter: { readonly count: number };
    refresh: NoMessageValues;
    download: NoMessageValues;
    deleteSelected: NoMessageValues;
    loadPeriod: { readonly period: string };
    loadRange: { readonly start: string; readonly end: string };
    draftVersion: { readonly version: number };
    setVersion: { readonly version: number };
    notAvailable: NoMessageValues;
    loadFailed: NoMessageValues;
    loadingRuns: NoMessageValues;
    loadError: { readonly error: string };
    deleted: { readonly count: number };
    abortFailed: { readonly message: string };
    abortError: NoMessageValues;
    clearSelection: NoMessageValues;
    compare: { readonly count: number };
    preferencesTitle: NoMessageValues;
    preferencesConfirm: NoMessageValues;
    preferencesCancel: NoMessageValues;
    pageSize: NoMessageValues;
    pageSizeOption: { readonly count: number };
  }
>({
  loadPeriod: {
    id: 'testStudio.resultsList.load.button',
    defaultMessage: 'Load: {period}',
    description:
      'Menu button of the Test Studio list of test runs that picks how far back to load. {period} is the chosen period, such as 2 weeks.',
  },
  loadRange: {
    id: 'testStudio.resultsList.load.range',
    defaultMessage: 'Load: {start} → {end}',
    description:
      'Menu button of the Test Studio list of test runs after a custom date range was chosen. {start} and {end} are the first and last dates, as YYYY-MM-DD.',
  },
  setVersion: {
    id: 'testStudio.resultsList.setVersion',
    defaultMessage: 'v{version}',
    description:
      'Badge beside the test set name of a run on the Test Studio list of test runs: the published version of the set the run scored, such as v3. {version} is the version number. Very short.',
  },
  draftVersion: {
    id: 'testStudio.resultsList.draftVersion',
    defaultMessage: 'current → v{version}',
    description:
      'Badge beside the test set name of a run that scored the set’s current labels while an annotation pass was heading toward a new version. {version} is that version number (shown after a v, as v3). "current" means the current labels.',
  },
  notAvailable: {
    id: 'testStudio.resultsList.notAvailable',
    defaultMessage: 'N/A',
    description: 'Context or Completed At cell of the Test Studio list of test runs when the run has no context or has not finished.',
  },
  loadFailed: {
    id: 'testStudio.resultsList.loadFailed',
    defaultMessage: 'Failed to load test runs',
    description: 'Error shown in place of the Test Studio list of test runs when the request failed without a message of its own.',
  },
  loadingRuns: {
    id: 'testStudio.resultsList.loading',
    defaultMessage: 'Loading test runs...',
    description: 'Shown in place of the Test Studio list of test runs while it loads.',
  },
  loadError: {
    id: 'testStudio.resultsList.loadError',
    defaultMessage: 'Error loading test runs: {error}',
    description:
      'Shown in place of the Test Studio list of test runs when it could not load. {error} is the error message, often in English.',
  },
  deleted: {
    id: 'testStudio.resultsList.deleted',
    defaultMessage: 'Successfully deleted {count, plural, one {# test run} other {# test runs}}',
    description: 'Notification after test runs were deleted from the Test Studio list. {count} is how many.',
  },
  abortFailed: {
    id: 'testStudio.resultsList.abortFailed',
    defaultMessage: 'Abort failed: {message}',
    description: 'Notification when the service refused to abort the selected test runs. {message} is its reason, often in English.',
  },
  abortError: {
    id: 'testStudio.resultsList.abortError',
    defaultMessage: 'Error aborting test runs',
    description: 'Notification when the request to abort the selected test runs failed.',
  },
  clearSelection: {
    id: 'testStudio.resultsList.clearSelection',
    defaultMessage: 'Clear selection',
    description: 'Button above the Test Studio list of test runs that deselects every selected run.',
  },
  compare: {
    id: 'testStudio.resultsList.compare',
    defaultMessage: 'Test Comparison ({count, number})',
    description:
      'Button above the Test Studio list of test runs that compares the selected runs. {count} is how many are selected (two or more).',
  },
  preferencesTitle: {
    id: 'testStudio.resultsList.preferences.title',
    defaultMessage: 'Preferences',
    description: 'Title of the Preferences dialog of the Test Studio list of test runs.',
  },
  preferencesConfirm: {
    id: 'testStudio.resultsList.preferences.confirm',
    defaultMessage: 'Confirm',
    description: 'Button that saves the Preferences dialog of the Test Studio list of test runs.',
  },
  preferencesCancel: {
    id: 'testStudio.resultsList.preferences.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the Preferences dialog of the Test Studio list of test runs without saving.',
  },
  pageSize: {
    id: 'testStudio.resultsList.preferences.pageSize',
    defaultMessage: 'Rows per page',
    description: 'Heading of the page-size choices in the Preferences dialog of the Test Studio list of test runs.',
  },
  pageSizeOption: {
    id: 'testStudio.resultsList.preferences.pageSizeOption',
    defaultMessage: '{count, plural, one {# row} other {# rows}}',
    description:
      'A page-size choice in the Preferences dialog of the Test Studio list of test runs. {count} is the number of rows per page.',
  },
  title: {
    id: 'testStudio.resultsList.title',
    defaultMessage: 'Test Results',
    description: 'Heading of the Test Studio list of test runs.',
  },
  refresh: {
    id: 'testStudio.resultsList.refresh',
    defaultMessage: 'Refresh test runs',
    description: 'Screen-reader label of the icon button that reloads the Test Studio list of test runs.',
  },
  download: {
    id: 'testStudio.resultsList.download',
    defaultMessage: 'Download test runs as CSV',
    description:
      'Screen-reader label of the icon button that downloads the test runs the Test Studio list shows, filtered as shown, as a CSV file.',
  },
  deleteSelected: {
    id: 'testStudio.resultsList.deleteSelected',
    defaultMessage: 'Delete selected test runs',
    description: 'Screen-reader label of the icon button that deletes the selected test runs, after a confirmation.',
  },
  counter: {
    id: 'testStudio.resultsList.counter',
    defaultMessage: '({count, number})',
    description: 'Count beside the heading of the Test Studio list of test runs: how many runs the list loaded.',
  },
  ceilingReached: {
    id: 'testStudio.resultsList.ceilingReached',
    defaultMessage: 'Showing the newest {count, number} runs in this range. Narrow the range to see older ones.',
    description:
      'Notice above the Test Studio list of test runs when the selected date range holds more runs than the list loads. {count} is that maximum, 5000.',
  },
  listIncomplete: {
    id: 'testStudio.resultsList.listIncomplete',
    defaultMessage: 'Some runs in this range could not be read, so this list leaves them out. Refresh the list, or narrow the range.',
    description:
      'Warning above the Test Studio list of test runs when the server ran out of time, or failed to read part of the range, and returned only some of the runs in the selected date range.',
  },
  'column.testRunId': {
    id: 'testStudio.resultsList.column.testRunId',
    defaultMessage: 'Test Run ID',
    description: 'Column header of the Test Studio list of test runs, and the name of that field in its filter.',
  },
  'column.testSetName': {
    id: 'testStudio.resultsList.column.testSetName',
    defaultMessage: 'Test Set Name',
    description: 'Column header of the Test Studio list of test runs, and the name of that field in its filter.',
  },
  'column.filesCount': {
    id: 'testStudio.resultsList.column.filesCount',
    defaultMessage: 'Files Count',
    description:
      'Column header of the Test Studio list of test runs (how many documents the run processed), and the name of that field in its filter.',
  },
  'column.configVersion': {
    id: 'testStudio.resultsList.column.configVersion',
    defaultMessage: 'Config Profile',
    description:
      'Column header of the Test Studio list of test runs (the configuration profile the run used), and the name of that field in its filter.',
  },
  'column.status': {
    id: 'testStudio.resultsList.column.status',
    defaultMessage: 'Status',
    description: 'Column header of the Test Studio list of test runs, and the name of that field in its filter.',
  },
  'column.context': {
    id: 'testStudio.resultsList.column.context',
    defaultMessage: 'Context',
    description:
      'Column header of the Test Studio list of test runs (the free-text note given when the run was started), and the name of that field in its filter.',
  },
  'column.createdAt': {
    id: 'testStudio.resultsList.column.createdAt',
    defaultMessage: 'Created At',
    description: 'Column header of the Test Studio list of test runs (when the run started), and the name of that field in its filter.',
  },
  'column.completedAt': {
    id: 'testStudio.resultsList.column.completedAt',
    defaultMessage: 'Completed At',
    description: 'Column header of the Test Studio list of test runs (when the run finished), and the name of that field in its filter.',
  },
  filterAriaLabel: {
    id: 'testStudio.resultsList.filterAriaLabel',
    defaultMessage: 'Filter test runs',
    description: 'Screen-reader label of the filter above the Test Studio list of test runs.',
  },
  filterPlaceholder: {
    id: 'testStudio.resultsList.filterPlaceholder',
    defaultMessage: 'Find test runs',
    description: 'Placeholder of the filter above the Test Studio list of test runs.',
  },
  filterConstraint: {
    id: 'testStudio.resultsList.filterConstraint',
    defaultMessage: 'In text, * matches any characters and ? matches one, for example Test Run ID = invoices-2026*.',
    description:
      'Hint under the filter of the Test Studio list of test runs. The * and ? are typed by the user and stay as they are; "Test Run ID" is the column name and "invoices-2026*" an example value.',
  },
  matchCount: {
    id: 'testStudio.resultsList.matchCount',
    defaultMessage: '{shown, number} of {total, plural, one {# run} other {# runs}}',
    description:
      'Beside the filter of the Test Studio list of test runs, while it filters. {shown} is how many runs match, {total} how many the list loaded.',
  },
  emptyTitle: {
    id: 'testStudio.resultsList.emptyTitle',
    defaultMessage: 'No test runs found',
    description: 'Heading of the Test Studio list of test runs when the selected date range holds none.',
  },
  emptyBody: {
    id: 'testStudio.resultsList.emptyBody',
    defaultMessage: 'No test runs available for the selected time period.',
    description: 'Text of the Test Studio list of test runs when the selected date range holds none.',
  },
});

const column = (key: RunFilterKey) => messages[`column.${key}`];

const TestResultsList = ({
  timePeriodHours,
  setTimePeriodHours,
  selectedItems,
  setSelectedItems,
  activeTestRuns = [],
  onTestComplete,
}: TestResultsListProps): React.JSX.Element => {
  const intl = useIntl();
  const { versions } = useConfigurationVersions();
  // A user who does not open the Configuration page gets profile names as text, not links to the access notice.
  const { groups } = useUserRole();
  const linkConfiguration = opensPage(CONFIGURATION_ROLES, groups);
  const { formatDateTime } = useFormatters();
  const paginationLabels = usePaginationLabels();
  const propertyFilterI18nStrings = usePropertyFilterI18nStrings();
  const valuesLabel = usePropertyFilterValuesLabel();
  const statusLabel = useTestRunStatusLabel();
  const [searchParams, setSearchParams] = useSearchParams();
  const [testRuns, setTestRuns] = useState<TestRunItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [isDeleteModalVisible, setIsDeleteModalVisible] = useState(false);
  const [isAbortModalVisible, setIsAbortModalVisible] = useState(false);
  const [isDateRangeModalVisible, setIsDateRangeModalVisible] = useState(false);
  const [customDateRange, setCustomDateRange] = useState<DateRange | null>(null);
  const [deleteLoading, setDeleteLoading] = useState(false);
  const [abortLoading, setAbortLoading] = useState(false);
  // Rows per page, persisted. Display only: the list loads every run in the range.
  const [pageSize, setPageSize] = useState<number>(DEFAULT_PAGE_SIZE);
  // The list loads every run in the range up to TEST_RUNS_CEILING, the newest first.
  // When that many come back the range may hold older ones, and the user is told to
  // narrow it rather than left wondering where a run went.
  const [reachedCeiling, setReachedCeiling] = useState(false);
  // The server could not read the whole range (it ran out of time, or a read failed) and
  // marks every run it returned, so a short list is not taken for the whole range.
  const [listIncomplete, setListIncomplete] = useState(false);
  // Narrows the table to the selected runs, pausing the filter, whose tokens stay as they were.
  const [showOnlySelected, setShowOnlySelected] = useState(false);
  // Nothing left to show only, so the toggle switches itself off.
  useEffect(() => {
    if (selectedItems.length === 0) setShowOnlySelected(false);
  }, [selectedItems.length]);

  // Load saved time period from localStorage on mount
  useEffect(() => {
    const savedTimePeriod = localStorage.getItem(TIME_PERIOD_STORAGE_KEY);
    if (savedTimePeriod) {
      const parsedPeriod = JSON.parse(savedTimePeriod);
      if (parsedPeriod !== timePeriodHours) {
        setTimePeriodHours(parsedPeriod);
      }
    }
    const savedPrefs = localStorage.getItem(PREFERENCES_STORAGE_KEY);
    if (savedPrefs) {
      try {
        const parsed = JSON.parse(savedPrefs);
        if (typeof parsed.pageSize === 'number' && PAGE_SIZE_OPTIONS.includes(parsed.pageSize)) {
          setPageSize(parsed.pageSize);
        }
      } catch {
        // Ignore malformed prefs — fall back to defaults.
      }
    }
  }, []);

  const handleTimePeriodChange = ({ detail }: { detail: { id: string } }): void => {
    if (detail.id === 'custom-range') {
      setIsDateRangeModalVisible(true);
      return;
    }
    const selectedOption = TIME_PERIOD_OPTIONS.find((opt) => opt.id === detail.id);
    if (selectedOption) {
      setCustomDateRange(null); // Clear custom range when switching to relative
      setTimePeriodHours(selectedOption.hours);
      localStorage.setItem(TIME_PERIOD_STORAGE_KEY, JSON.stringify(selectedOption.hours));
    }
  };

  // The filter runs in the browser over every loaded run: compound (and/or, with groups),
  // with * and ? in text values (runFilter.ts). It lives in the URL, so a filtered list can
  // be shared and survives a reload. The selection is the parent's, outside the collection,
  // so a filter change never drops it: find run A, select it, find run B, select it, compare.
  const urlFilter = searchParams.get(RUN_FILTER_PARAM);
  const filteringProperties = useMemo(
    () =>
      runFilteringProperties(
        {
          properties: {
            testRunId: intl.formatMessage(column('testRunId')),
            testSetName: intl.formatMessage(column('testSetName')),
            configVersion: intl.formatMessage(column('configVersion')),
            status: intl.formatMessage(column('status')),
            context: intl.formatMessage(column('context')),
            filesCount: intl.formatMessage(column('filesCount')),
            createdAt: intl.formatMessage(column('createdAt')),
            completedAt: intl.formatMessage(column('completedAt')),
          },
          valuesOf: valuesLabel,
        },
        PropertyFilterDateForm,
      ),
    [intl, valuesLabel],
  );
  // A status suggestion reads as the Status column shows it, in that text's order for the UI's
  // language; the filter matches the value.
  const filteringOptions = useMemo(
    () => runFilteringOptions(testRuns as unknown as Record<string, unknown>[], { status: statusLabel }, intl.locale),
    [testRuns, statusLabel, intl.locale],
  );

  const list = useLocaleCollection(testRuns, {
    propertyFiltering: {
      filteringProperties,
      defaultQuery: parseRunFilter(urlFilter) ?? EMPTY_RUN_FILTER,
      empty: <TableEmptyState title={intl.formatMessage(messages.emptyTitle)} description={intl.formatMessage(messages.emptyBody)} />,
      noMatch: <TableNoMatchState onClearFilter={() => applyFilter(EMPTY_RUN_FILTER)} />,
    },
    pagination: { pageSize },
    sorting: { defaultState: { sortingColumn: { sortingField: 'createdAt' }, isDescending: true } },
  });
  const { actions, filteredItemsCount, propertyFilterProps } = list;

  // A selection outlives the range it was made in: select run A, load another range to find
  // run B, select it, compare. A selected run the loaded range does not hold stays selected
  // with the row it had when it was selected, which is all the strip, Compare (by id), Delete
  // and Abort need. "Show only selected" lists every selected run: the loaded row where there
  // is one, the held row otherwise. It is its own collection, so its sorting and page are its
  // own and turning it off returns to the list exactly as it was.
  const loadedRunIds = useMemo(() => new Set(testRuns.map((run) => run.testRunId)), [testRuns]);
  const selectedRuns = useMemo(() => {
    const loaded = new Map(testRuns.map((run) => [run.testRunId, run]));
    return selectedItems.map((item) => loaded.get(item.testRunId) ?? item);
  }, [testRuns, selectedItems]);
  const selectedOnly = useLocaleCollection(selectedRuns, {
    pagination: { pageSize },
    sorting: { defaultState: { sortingColumn: { sortingField: 'createdAt' }, isDescending: true } },
  });
  const showingOnlySelected = showOnlySelected && selectedItems.length > 0;
  const { items, collectionProps, paginationProps } = showingOnlySelected ? selectedOnly : list;
  // Every row the table shows across its pages, filtered and sorted as it shows them: what the
  // download exports, so a filtered list downloads the runs it lists.
  const shownRuns = showingOnlySelected ? selectedOnly.allPageItems : list.allPageItems;

  /** Filters the list, and writes the filter to the URL (or removes it, when there is none). */
  function applyFilter(query: PropertyFilterQuery): void {
    actions.setPropertyFiltering(query);
    const serialized = serializeRunFilter(query);
    setSearchParams(
      (previous) => {
        const next = new URLSearchParams(previous);
        if (serialized) next.set(RUN_FILTER_PARAM, serialized);
        else next.delete(RUN_FILTER_PARAM);
        return next;
      },
      { replace: true },
    );
  }

  // A filter the URL gains while the list is open (Back, Forward, a link opened in place) is
  // applied too. One that cannot be read is ignored and taken out of the URL.
  useEffect(() => {
    const fromUrl = parseRunFilter(urlFilter);
    if (urlFilter && !fromUrl) {
      applyFilter(propertyFilterProps.query);
      return;
    }
    if (serializeRunFilter(fromUrl ?? EMPTY_RUN_FILTER) !== serializeRunFilter(propertyFilterProps.query)) {
      actions.setPropertyFiltering(fromUrl ?? EMPTY_RUN_FILTER);
    }
  }, [urlFilter]);

  const handleTestRunSelect = (testRunId: string): void => {
    window.location.hash = `#/test-studio?tab=results&testRunId=${testRunId}`;
  };

  const getTestRunIdCell = (item: TestRunItem) => <TestRunIdCell item={item} onSelect={handleTestRunSelect} />;
  // Which labels the run scored against, beside the set: a pinned version, or
  // current labels while a transition was open. Without it two runs of one set
  // can differ for a reason nothing on this table shows.
  const getTestSetNameCell = (item: TestRunItem) => (
    <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
      <TextCell text={item.testSetName} />
      {item.testSetVersion != null ? (
        <Badge color="grey">{intl.formatMessage(messages.setVersion, { version: item.testSetVersion })}</Badge>
      ) : item.testSetDraftVersion != null ? (
        <Badge color="blue">{intl.formatMessage(messages.draftVersion, { version: item.testSetDraftVersion })}</Badge>
      ) : null}
    </SpaceBetween>
  );
  const getContextCell = (item: TestRunItem) => <TextCell text={item.context || intl.formatMessage(messages.notAvailable)} />;

  const getStatusCell = (item: TestRunItem) => {
    const terminalStatuses = ['COMPLETE', 'PARTIAL_COMPLETE', 'FAILED', 'ABORTED'];

    if (!terminalStatuses.includes(item.status || '')) {
      return (
        <TestRunnerStatus
          testRunId={item.testRunId}
          createdAt={item.createdAt}
          onComplete={() => onTestComplete(item.testRunId)}
          onAbort={() => {
            setSelectedItems([item]);
            setIsAbortModalVisible(true);
          }}
        />
      );
    }
    return <TestRunStatusLabel status={item.status} />;
  };

  const fetchTestRuns = async () => {
    try {
      setLoading(true);
      const variables = customDateRange
        ? { startDateTime: customDateRange.startDateTime, endDateTime: customDateRange.endDateTime, maxItems: TEST_RUNS_CEILING }
        : { timePeriodHours, maxItems: TEST_RUNS_CEILING };
      const result = (await client.graphql({
        query: getTestRuns,
        variables,
      })) as GqlResult;

      const completedRuns = result.data.getTestRuns || [];
      setReachedCeiling(completedRuns.length >= TEST_RUNS_CEILING);
      setListIncomplete(completedRuns.some((run: { listIncomplete?: boolean | null } | null) => run?.listIncomplete === true));

      // Add active test runs with progress
      const activeRunsWithProgress = activeTestRuns.map((run) => ({
        testRunId: run.testRunId,
        testSetName: run.testSetName,
        status: 'RUNNING',
        isActive: true,
        progress: Math.min(90, Math.floor(((Date.now() - run.startTime.getTime()) / 1000 / 60) * 10)), // Simulate progress
        filesCount: run.filesCount || 0,
        createdAt: run.startTime.toISOString(),
        completedAt: null as string | null,
        // Empty rather than a placeholder, so the cell shows its own "N/A" in the user's language.
        context: run.context || '',
        configVersion: run.configVersion || null,
      }));

      // Filter out completed runs that match active run IDs to avoid duplicates
      const activeRunIds = new Set(activeTestRuns.map((run: ActiveTestRun) => run.testRunId));
      const filteredCompletedRuns = completedRuns.filter((run: TestRunItem) => !activeRunIds.has(run.testRunId));

      // Merge active and completed runs, active runs first
      const allRuns = [...activeRunsWithProgress, ...filteredCompletedRuns];
      setTestRuns(allRuns);
      setError(null);
    } catch (err) {
      console.error('Error fetching test runs:', err);
      const typedErr = err as { errors?: Array<{ message: string }> };
      const fetchErrorMsg =
        typedErr.errors?.length && typedErr.errors.length > 0
          ? typedErr.errors.map((e: { message: string }) => getErrorMessage(e, intl)).join('; ')
          : intl.formatMessage(messages.loadFailed);
      setError(fetchErrorMsg);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchTestRuns();
  }, [timePeriodHours, activeTestRuns, customDateRange]);

  const downloadToExcel = () => {
    // Convert test runs data to CSV format
    const csvData = shownRuns.map((run) => [
      run.testRunId,
      run.testSetName || '',
      run.context || '',
      formatConfigVersionText(run.configVersion, versions, run.configRevision),
      run.status,
      run.filesCount || 0,
      run.createdAt || '',
      run.completedAt || '',
    ]);

    const csvContent = testRunsCsv(csvData);

    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    const link = document.createElement('a');
    const url = URL.createObjectURL(blob);
    link.setAttribute('href', url);
    link.setAttribute('download', `test-results-${new Date().toISOString().split('T')[0]}.csv`);
    link.style.visibility = 'hidden';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  const handleRefresh = () => {
    fetchTestRuns();
  };

  const handleCompare = () => {
    if (selectedItems.length > 1) {
      const testRunIds = selectedItems.map((item) => item.testRunId);
      const testIdsParam = testRunIds.join(',');
      // The ids stay joined by a bare comma, as develop wrote them; URLSearchParams would write %2C.
      const query = ['tab=comparison', `testIds=${testIdsParam}`, `timePeriod=${timePeriodHours}`].join('&');
      window.location.hash = `#${TEST_STUDIO_PATH}?${query}`;
    }
  };

  const confirmDelete = async () => {
    try {
      setDeleteLoading(true);
      const testRunIds = selectedItems.map((item) => item.testRunId);

      const result = (await client.graphql({
        query: deleteTests,
        variables: { testRunIds },
      })) as GqlResult;

      const count = selectedItems.length;
      setSuccessMessage(intl.formatMessage(messages.deleted, { count }));
      setSelectedItems([]);
      setIsDeleteModalVisible(false);
      fetchTestRuns(); // Refresh the list

      // Clear success message after 5 seconds
      setTimeout(() => setSuccessMessage(null), 5000);

      return result.data.deleteTests;
    } catch (err) {
      console.error('Error deleting test runs:', err);
      console.error('Error details:', (err as { errors?: unknown }).errors);
      return false;
    } finally {
      setDeleteLoading(false);
    }
  };

  const confirmAbort = async () => {
    try {
      setAbortLoading(true);
      const testRunIds = selectedItems.map((item) => item.testRunId);

      const result = (await client.graphql({
        query: abortTestRuns,
        variables: { testRunIds },
      })) as GqlResult;

      const abortResult = result.data.abortTestRuns;
      if (abortResult.success) {
        const { success, warning } = abortSuccessMessages(abortResult, intl);
        setSuccessMessage(success);
        if (warning) {
          // Documents the abort could not confirm stopped may still be running.
          setErrorMessage(warning);
          setTimeout(() => setErrorMessage(null), 15000);
        }
        setSelectedItems([]);
        setIsAbortModalVisible(false);
        fetchTestRuns(); // Refresh the list

        // Clear success message after 5 seconds
        setTimeout(() => setSuccessMessage(null), 5000);
      } else {
        setErrorMessage(intl.formatMessage(messages.abortFailed, { message: extractGraphQLErrorMessage(abortResult.message ?? '', intl) }));
        setTimeout(() => setErrorMessage(null), 5000);
      }

      return abortResult;
    } catch (err) {
      setErrorMessage(intl.formatMessage(messages.abortError));
      setTimeout(() => setErrorMessage(null), 5000);
      return null;
    } finally {
      setAbortLoading(false);
    }
  };

  if (loading) return <div>{intl.formatMessage(messages.loadingRuns)}</div>;
  if (error) return <div>{intl.formatMessage(messages.loadError, { error })}</div>;

  // Each column fits its header in the language shown, and the two date columns their dates too.
  const columnDefinitions: TableProps.ColumnDefinition<TestRunItem>[] = [
    {
      id: 'testRunId',
      header: intl.formatMessage(column('testRunId')),
      cell: getTestRunIdCell,
      sortingField: 'testRunId',
      width: headerWidth(intl.formatMessage(column('testRunId')), 300),
    },
    {
      id: 'testSetName',
      header: intl.formatMessage(column('testSetName')),
      cell: getTestSetNameCell,
      sortingField: 'testSetName',
      width: headerWidth(intl.formatMessage(column('testSetName')), 150),
    },
    {
      id: 'filesCount',
      header: intl.formatMessage(column('filesCount')),
      cell: (item) => item.filesCount,
      sortingField: 'filesCount',
      width: headerWidth(intl.formatMessage(column('filesCount')), 100),
    },
    {
      id: 'configVersion',
      header: intl.formatMessage(column('configVersion')),
      cell: (item) => formatConfigVersionLink(item.configVersion, versions, undefined, item.configRevision, linkConfiguration),
      sortingField: 'configVersion',
      width: headerWidth(intl.formatMessage(column('configVersion')), 150),
    },
    {
      id: 'status',
      header: intl.formatMessage(column('status')),
      cell: getStatusCell,
      sortingField: 'status',
      // By the status label in the UI's language, not by the stored code. That label is what the
      // column shows once a run has finished; a running run sorts by its status label too, not by
      // the live progress text it shows meanwhile, which changes on every poll.
      sortingComparator: compareByShownText(
        (item: TestRunItem) => statusLabel(item.status),
        intl.locale,
        (item) => item.status ?? '',
      ),
      width: headerWidth(intl.formatMessage(column('status')), 200),
    },
    {
      id: 'context',
      header: intl.formatMessage(column('context')),
      cell: getContextCell,
      sortingField: 'context',
      width: headerWidth(intl.formatMessage(column('context')), 200),
    },
    {
      id: 'createdAt',
      header: intl.formatMessage(column('createdAt')),
      width: dateTimeColumnWidth(intl.formatMessage(column('createdAt')), formatDateTime, 120),
      cell: (item) => formatDateTime(new Date(item.createdAt)),
      sortingField: 'createdAt',
    },
    {
      id: 'completedAt',
      header: intl.formatMessage(column('completedAt')),
      width: dateTimeColumnWidth(intl.formatMessage(column('completedAt')), formatDateTime, 120),
      cell: (item) => (item.completedAt ? formatDateTime(new Date(item.completedAt)) : intl.formatMessage(messages.notAvailable)),
      sortingField: 'completedAt',
    },
  ];

  const timePeriodItems = TIME_PERIOD_OPTIONS.map(({ id, message }) => ({ id, text: intl.formatMessage(message) }));
  const selectedTimePeriod = TIME_PERIOD_OPTIONS.find((opt) => opt.hours === timePeriodHours);

  return (
    <SpaceBetween size="s">
      {successMessage && (
        <Flashbar
          items={[
            {
              type: 'success',
              content: successMessage,
              dismissible: true,
              onDismiss: () => setSuccessMessage(null),
            },
          ]}
        />
      )}
      {errorMessage && (
        <Flashbar
          items={[
            {
              type: 'error',
              content: errorMessage,
              dismissible: true,
              onDismiss: () => setErrorMessage(null),
            },
          ]}
        />
      )}
      {listIncomplete && <Alert type="warning">{intl.formatMessage(messages.listIncomplete)}</Alert>}
      {reachedCeiling && <Alert type="info">{intl.formatMessage(messages.ceilingReached, { count: TEST_RUNS_CEILING })}</Alert>}
      <TableHeader
        // The counter is the runs loaded, and nothing else: the filter shows how many of them
        // match, and the strip under it how many are selected. The parent ``TestStudioLayout``
        // holds the selection, so it persists across the Sets / Executions / Results /
        // Comparison tabs until the user clears it or Test Studio unmounts.
        title={intl.formatMessage(messages.title)}
        counter={intl.formatMessage(messages.counter, { count: testRuns.length })}
        actionButtons={
          <SpaceBetween direction="horizontal" size="xs">
            <ButtonDropdown loading={loading} onItemClick={handleTimePeriodChange} items={timePeriodItems}>
              {customDateRange
                ? (() => {
                    const s = new Date(customDateRange.startDateTime);
                    const e = new Date(customDateRange.endDateTime);
                    const fmt = (d: Date) =>
                      `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`;
                    return intl.formatMessage(messages.loadRange, { start: fmt(s), end: fmt(e) });
                  })()
                : intl.formatMessage(messages.loadPeriod, {
                    period: selectedTimePeriod ? intl.formatMessage(selectedTimePeriod.message) : '',
                  })}
            </ButtonDropdown>
            <Button
              iconName="refresh"
              variant="normal"
              loading={loading}
              onClick={handleRefresh}
              ariaLabel={intl.formatMessage(messages.refresh)}
            />
            <Button
              iconName="download"
              variant="normal"
              loading={loading}
              onClick={downloadToExcel}
              ariaLabel={intl.formatMessage(messages.download)}
            />
            <Button
              iconName="remove"
              ariaLabel={intl.formatMessage(messages.deleteSelected)}
              variant="normal"
              onClick={() => setIsDeleteModalVisible(true)}
              disabled={selectedItems.length === 0}
              loading={deleteLoading}
            />
            {selectedItems.length > 0 && (
              // Selections live in the parent ``TestStudioLayout``'s React
              // state, so they survive tab changes within Test Studio (a
              // deliberate UX choice — the user often selects on Executions
              // then clicks through to Comparison). Give the user an easy
              // escape hatch when the persisted selection is no longer
              // wanted; without this the only ways to clear were the
              // per-row checkboxes or reloading the page.
              <Button variant="normal" onClick={() => setSelectedItems([])}>
                {intl.formatMessage(messages.clearSelection)}
              </Button>
            )}
            {selectedItems.length > 1 && (
              <Button iconName={'compare' as unknown as IconProps.Name} variant="normal" onClick={handleCompare}>
                {intl.formatMessage(messages.compare, { count: selectedItems.length })}
              </Button>
            )}
          </SpaceBetween>
        }
      />
      <Table
        // Mounts again when a column's width changes, so a language switch takes the new language's widths.
        key={columnWidthsKey(columnDefinitions)}
        resizableColumns
        items={items}
        selectedItems={selectedItems}
        onSelectionChange={({ detail }) => setSelectedItems(detail.selectedItems)}
        trackBy="testRunId"
        sortingColumn={collectionProps.sortingColumn}
        sortingDescending={collectionProps.sortingDescending}
        onSortingChange={collectionProps.onSortingChange}
        wrapLines={false}
        columnDefinitions={columnDefinitions}
        selectionType="multi"
        filter={
          <SpaceBetween size="s">
            <PropertyFilter
              query={propertyFilterProps.query}
              onChange={({ detail }) => applyFilter(detail)}
              filteringProperties={propertyFilterProps.filteringProperties}
              filteringOptions={filteringOptions}
              enableTokenGroups
              i18nStrings={propertyFilterI18nStrings}
              filteringAriaLabel={intl.formatMessage(messages.filterAriaLabel)}
              filteringPlaceholder={intl.formatMessage(messages.filterPlaceholder)}
              filteringConstraintText={intl.formatMessage(messages.filterConstraint)}
              countText={intl.formatMessage(messages.matchCount, { shown: filteredItemsCount ?? testRuns.length, total: testRuns.length })}
              expandToViewport
              disabled={showingOnlySelected}
            />
            {selectedItems.length > 0 && (
              <SelectedRunsStrip
                runs={selectedItems.map((item) => ({ runId: item.testRunId, inRange: loadedRunIds.has(item.testRunId) }))}
                onDeselect={(index) => setSelectedItems(selectedItems.filter((_, i) => i !== index))}
                showOnlySelected={showingOnlySelected}
                onShowOnlySelectedChange={setShowOnlySelected}
              />
            )}
          </SpaceBetween>
        }
        empty={collectionProps.empty}
        loading={loading}
        stickyHeader
        pagination={
          <Pagination
            currentPageIndex={paginationProps.currentPageIndex}
            pagesCount={paginationProps.pagesCount}
            onChange={paginationProps.onChange}
            ariaLabels={paginationLabels}
          />
        }
        preferences={
          <CollectionPreferences
            title={intl.formatMessage(messages.preferencesTitle)}
            confirmLabel={intl.formatMessage(messages.preferencesConfirm)}
            cancelLabel={intl.formatMessage(messages.preferencesCancel)}
            preferences={{ pageSize }}
            pageSizePreference={{
              title: intl.formatMessage(messages.pageSize),
              options: PAGE_SIZE_OPTIONS.map((v) => ({ value: v, label: intl.formatMessage(messages.pageSizeOption, { count: v }) })),
            }}
            onConfirm={({ detail }) => {
              const nextPageSize = detail.pageSize ?? pageSize;
              setPageSize(nextPageSize);
              localStorage.setItem(PREFERENCES_STORAGE_KEY, JSON.stringify({ pageSize: nextPageSize }));
            }}
          />
        }
      />

      <DeleteTestModal
        visible={isDeleteModalVisible}
        onDismiss={() => setIsDeleteModalVisible(false)}
        onConfirm={confirmDelete}
        selectedItems={selectedItems}
        itemType="testRun"
        loading={deleteLoading}
      />

      <AbortTestModal
        visible={isAbortModalVisible}
        onDismiss={() => setIsAbortModalVisible(false)}
        onConfirm={confirmAbort}
        selectedItems={selectedItems}
        loading={abortLoading}
      />

      <DateRangeModal
        visible={isDateRangeModalVisible}
        onDismiss={() => setIsDateRangeModalVisible(false)}
        onApply={(dateRange) => {
          setIsDateRangeModalVisible(false);
          setCustomDateRange(dateRange);
        }}
      />
    </SpaceBetween>
  );
};

export default TestResultsList;
