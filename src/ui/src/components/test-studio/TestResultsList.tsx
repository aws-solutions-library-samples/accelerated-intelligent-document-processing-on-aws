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
import type { IconProps } from '@cloudscape-design/components';
import { useCollection, type PropertyFilterQuery } from '@cloudscape-design/collection-hooks';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { useSearchParams } from 'react-router';
import { generateClient } from '../../api/client-shim';
import { getTestRuns, deleteTests, abortTestRuns } from '../../graphql/generated';
import { abortSuccessMessages } from './abortResultMessages';
import DeleteTestModal from './DeleteTestModal';
import AbortTestModal from './AbortTestModal';
import DateRangeModal from '../common/DateRangeModal';
import { usePaginationLabels } from '../common/labels';
import TestRunnerStatus from './TestRunnerStatus';
import { TableEmptyState, TableHeader, TableNoMatchState } from '../common/table';
import useUserRole from '../../hooks/use-user-role';
import { CONFIGURATION_ROLES, opensPage } from '../../routes/page-roles';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import { formatConfigVersionLink, formatConfigVersionText } from './utils/configVersionUtils';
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

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type GqlResult = { data: Record<string, any> };

const client = generateClient();

const TIME_PERIOD_OPTIONS = [
  { id: 'refresh-2h', hours: 2, text: '2 hrs' },
  { id: 'refresh-4h', hours: 4, text: '4 hrs' },
  { id: 'refresh-8h', hours: 8, text: '8 hrs' },
  { id: 'refresh-1d', hours: 24, text: '1 day' },
  { id: 'refresh-2d', hours: 48, text: '2 days' },
  { id: 'refresh-1w', hours: 168, text: '1 week' },
  { id: 'refresh-2w', hours: 336, text: '2 weeks' },
  { id: 'refresh-1m', hours: 720, text: '30 days' },
  { id: 'custom-range', hours: -1, text: 'Custom range...' },
].map((option) => ({ ...option, text: option.text }));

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
      color: '#0073bb',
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
  }
>({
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
  const filteringOptions = useMemo(() => runFilteringOptions(testRuns as unknown as Record<string, unknown>[]), [testRuns]);

  const list = useCollection(testRuns, {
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
  const selectedOnly = useCollection(selectedRuns, {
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
        <Badge color="grey">v{item.testSetVersion}</Badge>
      ) : item.testSetDraftVersion != null ? (
        <Badge color="blue">current &rarr; v{item.testSetDraftVersion}</Badge>
      ) : null}
    </SpaceBetween>
  );
  const getContextCell = (item: TestRunItem) => <TextCell text={item.context || 'N/A'} />;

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
    return item.status;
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
        context: run.context || 'N/A',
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
          ? typedErr.errors.map((e: { message: string }) => e.message).join('; ')
          : 'Failed to load test runs';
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
    const headers = ['Test Run ID', 'Test Set', 'Context', 'Config Profile', 'Status', 'Files Count', 'Created At', 'Completed At'];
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

    const csvContent = [headers, ...csvData].map((row) => row.map((field) => `"${field}"`).join(',')).join('\n');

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
      window.location.hash = `#/test-studio?tab=comparison&testIds=${testIdsParam}&timePeriod=${timePeriodHours}`;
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
      setSuccessMessage(`Successfully deleted ${count} test run${count > 1 ? 's' : ''}`);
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
        const { success, warning } = abortSuccessMessages(abortResult);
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
        setErrorMessage(`Abort failed: ${abortResult.message}`);
        setTimeout(() => setErrorMessage(null), 5000);
      }

      return abortResult;
    } catch (err) {
      setErrorMessage('Error aborting test runs');
      setTimeout(() => setErrorMessage(null), 5000);
      return null;
    } finally {
      setAbortLoading(false);
    }
  };

  if (loading) return <div>Loading test runs...</div>;
  if (error) return <div>Error loading test runs: {error}</div>;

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
            <ButtonDropdown loading={loading} onItemClick={handleTimePeriodChange} items={TIME_PERIOD_OPTIONS}>
              {customDateRange
                ? (() => {
                    const s = new Date(customDateRange.startDateTime);
                    const e = new Date(customDateRange.endDateTime);
                    const fmt = (d: Date) =>
                      `${d.getUTCFullYear()}-${String(d.getUTCMonth() + 1).padStart(2, '0')}-${String(d.getUTCDate()).padStart(2, '0')}`;
                    return `Load: ${fmt(s)} → ${fmt(e)}`;
                  })()
                : `Load: ${TIME_PERIOD_OPTIONS.find((opt) => opt.hours === timePeriodHours)?.text || ''}`}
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
                Clear selection
              </Button>
            )}
            {selectedItems.length > 1 && (
              <Button iconName={'compare' as unknown as IconProps.Name} variant="normal" onClick={handleCompare}>
                Test Comparison ({selectedItems.length})
              </Button>
            )}
          </SpaceBetween>
        }
      />
      <Table
        resizableColumns
        items={items}
        selectedItems={selectedItems}
        onSelectionChange={({ detail }) => setSelectedItems(detail.selectedItems)}
        trackBy="testRunId"
        sortingColumn={collectionProps.sortingColumn}
        sortingDescending={collectionProps.sortingDescending}
        onSortingChange={collectionProps.onSortingChange}
        wrapLines={false}
        columnDefinitions={[
          {
            id: 'testRunId',
            header: intl.formatMessage(column('testRunId')),
            cell: getTestRunIdCell,
            sortingField: 'testRunId',
            width: 300,
          },
          {
            id: 'testSetName',
            header: intl.formatMessage(column('testSetName')),
            cell: getTestSetNameCell,
            sortingField: 'testSetName',
            width: 150,
          },
          {
            id: 'filesCount',
            header: intl.formatMessage(column('filesCount')),
            cell: (item) => item.filesCount,
            sortingField: 'filesCount',
            width: 100,
          },
          {
            id: 'configVersion',
            header: intl.formatMessage(column('configVersion')),
            cell: (item) => formatConfigVersionLink(item.configVersion, versions, undefined, item.configRevision, linkConfiguration),
            sortingField: 'configVersion',
            width: 150,
          },
          {
            id: 'status',
            header: intl.formatMessage(column('status')),
            cell: getStatusCell,
            sortingField: 'status',
            width: 200,
          },
          {
            id: 'context',
            header: intl.formatMessage(column('context')),
            cell: getContextCell,
            sortingField: 'context',
            width: 200,
          },
          {
            id: 'createdAt',
            header: intl.formatMessage(column('createdAt')),
            cell: (item) => formatDateTime(new Date(item.createdAt)),
            sortingField: 'createdAt',
          },
          {
            id: 'completedAt',
            header: intl.formatMessage(column('completedAt')),
            cell: (item) => (item.completedAt ? formatDateTime(new Date(item.completedAt)) : 'N/A'),
            sortingField: 'completedAt',
          },
        ]}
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
            title="Preferences"
            confirmLabel="Confirm"
            cancelLabel="Cancel"
            preferences={{ pageSize }}
            pageSizePreference={{
              title: 'Rows per page',
              options: PAGE_SIZE_OPTIONS.map((v) => ({ value: v, label: `${v} rows` })),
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
        itemType="test run"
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
