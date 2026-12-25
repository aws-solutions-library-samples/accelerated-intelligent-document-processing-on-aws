// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useEffect, useState, useMemo } from 'react';
import { Alert, Button, Table, Pagination, TextFilter, Box, Link, SpaceBetween } from '@cloudscape-design/components';
import useLocaleCollection from '../../hooks/use-locale-collection';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../../api/client-shim';
import { fetchSharedAuthSession } from '../../api/auth-session';
import { useNavigate } from 'react-router';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';

interface DateRange {
  startDateTime: string;
  endDateTime: string;
}

import useDocumentsContext from '../../contexts/documents';
import { Document } from '../../types/documents';
import useSettingsContext from '../../contexts/settings';
import useAppContext from '../../contexts/app';
import useUserRole from '../../hooks/use-user-role';
import { CONFIGURATION_ROLES, opensPage } from '../../routes/page-roles';
import useAttributeLookup from '../../hooks/use-attribute-lookup';
import AttributeFilter from './AttributeFilter';

import mapDocumentsAttributes from '../common/map-document-attributes';
import { usePaginationLabels } from '../common/labels';
import useLocalStorage from '../common/local-storage';
import { exportToExcel } from '../common/download-func';
import DeleteDocumentModal from '../common/DeleteDocumentModal';
import ReprocessDocumentModal from '../common/ReprocessDocumentModal';
import AbortWorkflowModal from '../common/AbortWorkflowModal';
import AddProcessedDocumentsModal, { type PreselectedDocument } from '../test-studio/AddProcessedDocumentsModal';
import DateRangeModal from '../common/DateRangeModal';
import { isPendingForReviewer } from './reviewer-pending-filter';
import { exportDocuments, triggerBrowserDownload } from '../document-panel/document-export';
import type { ExportErrorEntry, ExportProgress, ExportScope } from '../document-panel/document-export';
import { DownloadOptionsModal, DownloadProgressModal } from '../document-panel/DocumentDownloadModals';
import { claimReview, releaseReview } from '../../graphql/generated';
import { claimSelectedReviews, type ClaimedReview } from './claim-selected-reviews';
import { releaseSelectedReviews, type ReleasedReview } from './release-selected-reviews';

import type { MappedDocument } from './documents-table-config';
import BulkSkipModal from '../review-bulk/BulkSkipModal';
import type { BulkSkipMode } from '../review-bulk/BulkSkipModal';
import BulkResultsModal from '../review-bulk/BulkResultsModal';
import type { BulkResultRow } from '../review-bulk/BulkResultsTable';
import SendToReviewModal from '../review-bulk/SendToReviewModal';
import { buildReviewMenuItems } from '../review-bulk/review-menu-items';
import useReviewActionSettings from '../review-bulk/use-review-action-settings';
import { isHitlReviewFinished, LegacyHitlStatus, ReviewStatus } from '../common/review-status';
import { jobDetailPath } from '../../routes/constants';
import {
  DocumentsPreferences,
  DocumentsCommonHeader,
  DocumentViewSelector,
  COLUMN_DEFINITIONS_MAIN,
  KEY_COLUMN_ID,
  UNIQUE_TRACK_ID,
  TEST_RUN_COLUMN_ID,
  listTitleMessages,
  selectionLabels,
  DEFAULT_PREFERENCES,
  DEFAULT_SORT_COLUMN,
} from './documents-table-config';
import { testExecutionsHref } from '../../routes/constants';

import { filterCounterText, TableEmptyState, TableNoMatchState } from '../common/table';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import { formatConfigVersionText } from '../test-studio/utils/configVersionUtils';

import '@cloudscape-design/global-styles/index.css';

const logger = new ConsoleLogger('DocumentList');

const messages = defineMessages<{
  downloadFailed: { readonly error: string };
  unknownError: NoMessageValues;
  bulkSkipJobStarted: NoMessageValues;
  bulkSkipResults: NoMessageValues;
  sendToReviewResults: NoMessageValues;
  emptyTitle: NoMessageValues;
  emptyBody: NoMessageValues;
  emptyReviewerTitle: NoMessageValues;
  emptyReviewerBody: NoMessageValues;
  emptyTestTitle: NoMessageValues;
  emptyTestBody: { readonly link: MessageTag };
  claimRefused: NoMessageValues;
  releaseRefused: NoMessageValues;
  exportHydrating: { readonly count: number };
  exportLoadingDetails: NoMessageValues;
  testViewDestructiveDisabled: NoMessageValues;
  loading: NoMessageValues;
  filterAriaLabel: NoMessageValues;
  filterPlaceholder: NoMessageValues;
  emptyAttributeTitle: NoMessageValues;
  emptyAttributeBody: NoMessageValues;
  emptyAttributeClear: NoMessageValues;
}>({
  downloadFailed: {
    id: 'documents.list.downloadFailed',
    defaultMessage: 'Download failed: {error}',
    description: 'Error notification when the bulk document export fails. {error} is the error message.',
  },
  unknownError: {
    id: 'documents.list.unknownError',
    defaultMessage: 'Unknown error',
    description: 'Used as the error of a failed bulk document export when there is no error message.',
  },
  bulkSkipJobStarted: {
    id: 'documents.list.bulkSkipJobStarted',
    defaultMessage: 'Skip All Reviews is running as a background job.',
    description: 'Success notification when bulk Skip All Reviews is too large to run at once and starts as a background job.',
  },
  bulkSkipResults: {
    id: 'documents.list.bulkSkipResults',
    defaultMessage: 'Skip All Reviews results',
    description: 'Title of the results dialog of a bulk Skip All Reviews run from the Document List.',
  },
  sendToReviewResults: {
    id: 'documents.list.sendToReviewResults',
    defaultMessage: 'Send to review results',
    description: 'Title of the results dialog of Send to review from the Document List.',
  },
  emptyTitle: {
    id: 'documents.list.empty.title',
    defaultMessage: 'No documents',
    description: 'Heading of the empty Document List when the loaded period holds no document.',
  },
  emptyBody: {
    id: 'documents.list.empty.body',
    defaultMessage: 'No documents found.',
    description: 'Text under the heading of the empty Document List.',
  },
  emptyReviewerTitle: {
    id: 'documents.list.emptyReviewer.title',
    defaultMessage: 'No pending reviews',
    description: 'Heading of the empty Document List for a reviewer, who only sees documents waiting for review.',
  },
  emptyReviewerBody: {
    id: 'documents.list.emptyReviewer.body',
    defaultMessage: 'There are no documents waiting for your review at this time.',
    description: 'Text under the heading of the empty Document List for a reviewer.',
  },
  emptyTestTitle: {
    id: 'documents.list.emptyTest.title',
    defaultMessage: 'No Test Studio documents',
    description: 'Heading of the empty Document List in the Test Studio view.',
  },
  emptyTestBody: {
    id: 'documents.list.emptyTest.body',
    defaultMessage: 'No test run submitted documents in this time period. Widen the range with Load, or see <link>Test Executions</link>.',
    description:
      'Text under the heading of the empty Document List in the Test Studio view. "Load" is the button that chooses the period; the <link> phrase is the name of the Test Executions page and opens it.',
  },
  claimRefused: {
    id: 'documents.list.claimRefused',
    defaultMessage: 'Start Review was refused',
    description:
      'Heading of the error alert listing the documents the server refused to claim for review; "Start Review" is the menu action.',
  },
  releaseRefused: {
    id: 'documents.list.releaseRefused',
    defaultMessage: 'Release Review was refused',
    description:
      'Heading of the error alert listing the documents the server refused to release from review; "Release Review" is the menu action.',
  },
  exportHydrating: {
    id: 'documents.list.export.hydrating',
    defaultMessage: 'Loading details for {count, plural, one {# document} other {# documents}}…',
    description: 'Progress line of the bulk export dialog while the selected documents are fetched. {count} is how many are selected.',
  },
  exportLoadingDetails: {
    id: 'documents.list.export.loadingDetails',
    defaultMessage: 'Loading document details…',
    description: 'Progress line of the bulk export dialog after each batch of documents is fetched.',
  },
  testViewDestructiveDisabled: {
    id: 'documents.list.testViewDestructiveDisabled',
    defaultMessage: 'Test Studio documents are managed by their test run — use Test Executions to rerun or delete a run',
    description:
      'Tooltip of the disabled Abort, Reprocess and Delete buttons in the Test Studio view of the Document List. "Test Executions" is the name of a page.',
  },
  loading: {
    id: 'documents.list.loading',
    defaultMessage: 'Loading documents',
    description: 'Text shown in the Document List table while the documents load.',
  },
  filterAriaLabel: {
    id: 'documents.list.filterAriaLabel',
    defaultMessage: 'Filter documents',
    description: 'Screen-reader label of the search field above the Document List table.',
  },
  filterPlaceholder: {
    id: 'documents.list.filterPlaceholder',
    defaultMessage: 'Find documents',
    description: 'Placeholder of the search field above the Document List table.',
  },
  emptyAttributeTitle: {
    id: 'documents.list.emptyAttribute.title',
    defaultMessage: 'No matching documents',
    description: 'Heading of the empty Document List when the attribute filter matches none of the loaded documents.',
  },
  emptyAttributeBody: {
    id: 'documents.list.emptyAttribute.body',
    defaultMessage: 'No document loaded for this time period has that attribute value.',
    description: 'Text under the heading of the empty Document List when the attribute filter matches none of the loaded documents.',
  },
  emptyAttributeClear: {
    id: 'documents.list.emptyAttribute.clear',
    defaultMessage: 'Clear attribute filter',
    description: 'Button in the empty Document List that removes the attribute filter.',
  },
});

/** The Excel export's file names (without the extension), by document source. */
const EXCEL_EXPORT_NAMES = { production: 'Document-List', test: 'Test-Studio-Document-List' } as const;

/**
 * Documents hydrated per round before a bulk export. Matches the exporter's own
 * fetch concurrency so a large selection cannot fan out unbounded.
 */
const HYDRATION_CHUNK_SIZE = 5;

/**
 * Width of the Find documents field. Roughly double Cloudscape's content-sized
 * default for a TextFilter sharing a horizontal container, which is cramped for
 * document keys — they are S3 object keys and often carry a folder prefix.
 */
const FILTER_WIDTH = '340px';

const DocumentList = (): React.JSX.Element => {
  const { versions } = useConfigurationVersions();
  const [documentList, setDocumentList] = useState<MappedDocument[]>([]);
  const [isDeleteModalVisible, setIsDeleteModalVisible] = useState(false);
  const [isReprocessModalVisible, setIsReprocessModalVisible] = useState(false);
  const [isAbortModalVisible, setIsAbortModalVisible] = useState(false);
  const [isDeleteLoading, setIsDeleteLoading] = useState(false);
  const [isReprocessLoading, setIsReprocessLoading] = useState(false);
  const [isAbortLoading, setIsAbortLoading] = useState(false);
  const [isDateRangeModalVisible, setIsDateRangeModalVisible] = useState(false);
  // The selection the add-to-test-set dialog was opened with; null while it is closed.
  const [addToTestSetDocuments, setAddToTestSetDocuments] = useState<PreselectedDocument[] | null>(null);
  const [addToTestSetMessage, setAddToTestSetMessage] = useState<string | null>(null);
  const [currentUsername, setCurrentUsername] = useState('');
  // Server refusals from the last Start Review or Release Review, shown above the table.
  const [reviewRefusal, setReviewRefusal] = useState<{ header: string; messages: string[] } | null>(null);
  const { settings } = useSettingsContext();
  const { currentCredentials, setErrorMessage, setSuccessMessage } = useAppContext();
  const reviewSettings = useReviewActionSettings();
  const intl = useIntl();
  const paginationLabels = usePaginationLabels();
  // Bulk Skip All Reviews / Send to review: the open dialog and the last results.
  const [bulkSkip, setBulkSkip] = useState<{ mode: BulkSkipMode; keys: string[] } | null>(null);
  const [sendKeys, setSendKeys] = useState<string[] | null>(null);
  const [bulkResults, setBulkResults] = useState<{
    header: string;
    counts: { outcome: string; count: number }[];
    results: BulkResultRow[];
    exportName: string;
  } | null>(null);
  const { isAdmin, isAuthor, isViewer, isReviewerOnly, canWrite, canReview, canWorkReviewQueues, hasTestStudio, groups } = useUserRole();
  // A Reviewer's or an Annotator's profile names are text: the Configuration page is not theirs.
  const linkConfiguration = opensPage(CONFIGURATION_ROLES, groups);
  // The groups lookupDocumentsByAttribute accepts. Its results are already limited
  // to the caller's configuration scope, and they only narrow the loaded list.
  const canLookUpAttributes = isAdmin || isAuthor || isViewer;
  const attributeLookup = useAttributeLookup(!!canLookUpAttributes);
  const navigate = useNavigate();

  // Bulk artifact download (ZIP) for the selected documents
  const [downloadScope, setDownloadScope] = useState<ExportScope | null>(null);
  const [pendingDownloadScope, setPendingDownloadScope] = useState<ExportScope | null>(null);
  const [includePageImages, setIncludePageImages] = useState(false);
  const [includeSourceDocument, setIncludeSourceDocument] = useState(false);
  const [isDownloadInProgress, setIsDownloadInProgress] = useState(false);
  const [isDownloadFinished, setIsDownloadFinished] = useState(false);
  const [downloadProgress, setDownloadProgress] = useState<ExportProgress | null>(null);
  const [downloadErrors, setDownloadErrors] = useState<ExportErrorEntry[]>([]);
  const [downloadDocumentCount, setDownloadDocumentCount] = useState(0);
  const [isDownloadCancelling, setIsDownloadCancelling] = useState(false);
  const [downloadAbortController, setDownloadAbortController] = useState<AbortController | null>(null);

  // Get current username on mount
  useEffect(() => {
    const getUsername = async () => {
      try {
        const session = await fetchSharedAuthSession();
        setCurrentUsername((session?.tokens?.idToken?.payload?.['cognito:username'] as string) || '');
      } catch (e) {
        logger.error('Error getting username', e);
      }
    };
    getUsername();
  }, []);

  const {
    documents,
    isDocumentsListLoading,
    setIsDocumentsListLoading,
    setPeriodsToLoad,
    setSelectedItems,
    setToolsOpen,
    periodsToLoad,
    customDateRange,
    setCustomDateRange,
    documentView,
    setDocumentView,
    latestTruncated,
    getDocumentDetailsFromIds,
    deleteDocuments,
    reprocessDocuments,
    abortWorkflows,
    hasListBeenLoaded,
  } = useDocumentsContext();

  const isTestView = documentView === 'TEST';

  const [preferences, setPreferences] = useLocalStorage('documents-list-preferences', DEFAULT_PREFERENCES);

  // Trigger document list load when DocumentList mounts for the first time.
  // The useGraphQlApi hook no longer auto-triggers listDocuments on mount (to avoid
  // unnecessary API calls on non-list pages like document details or config).
  // If the list has already been loaded (e.g., navigating back from document details),
  // display the cached documents immediately — no re-fetch needed.
  // The user can always click Refresh to force a fresh fetch.
  useEffect(() => {
    if (!isDocumentsListLoading && !hasListBeenLoaded) {
      setIsDocumentsListLoading(true);
    }
  }, []);

  // Filter documents for reviewers - show only pending HITL reviews (not finished)
  // Note: Server-side RBAC filtering is now applied in the listDocuments resolver.
  // Reviewer-only users receive only HITL-pending + their own completed reviews from the API.
  // This client-side filter is a secondary safety net (see isPendingForReviewer).
  const attributeMatches = attributeLookup.result?.objectKeys ?? null;
  const filteredDocumentList = useMemo(() => {
    const visible = isReviewerOnly ? documentList.filter((doc) => isPendingForReviewer(doc, currentUsername)) : documentList;
    return attributeMatches ? visible.filter((doc) => attributeMatches.has(doc.objectKey)) : visible;
  }, [documentList, isReviewerOnly, currentUsername, attributeMatches]);

  // Matches the lookup returned that the loaded period does not hold.
  const attributeMatchesOutside = useMemo(() => {
    if (!attributeMatches) return 0;
    const loaded = new Set(documentList.map((doc) => doc.objectKey));
    return [...attributeMatches].filter((key) => !loaded.has(key)).length;
  }, [documentList, attributeMatches]);

  // Custom empty state for reviewers
  const emptyState = useMemo(() => {
    if (attributeMatches) {
      return (
        <TableEmptyState
          title={intl.formatMessage(messages.emptyAttributeTitle)}
          description={intl.formatMessage(messages.emptyAttributeBody)}
          action={<Button onClick={attributeLookup.clear}>{intl.formatMessage(messages.emptyAttributeClear)}</Button>}
        />
      );
    }
    if (isReviewerOnly) {
      return (
        <Box margin={{ vertical: 'xs' }} textAlign="center" color="inherit">
          <SpaceBetween size="xxs">
            <div>
              <b>
                <FormattedMessage {...messages.emptyReviewerTitle} />
              </b>
              <Box variant="p" color="inherit">
                <FormattedMessage {...messages.emptyReviewerBody} />
              </Box>
            </div>
          </SpaceBetween>
        </Box>
      );
    }
    if (isTestView) {
      // An empty test view usually means the date range predates the runs rather
      // than that there are none, so point at the run list instead of stopping at
      // "no documents".
      return (
        <Box margin={{ vertical: 'xs' }} textAlign="center" color="inherit">
          <SpaceBetween size="xxs">
            <div>
              <b>
                <FormattedMessage {...messages.emptyTestTitle} />
              </b>
              <Box variant="p" color="inherit">
                <FormattedMessage
                  {...messages.emptyTestBody}
                  values={{ link: (chunks) => <Link href={testExecutionsHref()}>{chunks}</Link> }}
                />
              </Box>
            </div>
          </SpaceBetween>
        </Box>
      );
    }
    return <TableEmptyState title={intl.formatMessage(messages.emptyTitle)} description={intl.formatMessage(messages.emptyBody)} />;
  }, [isReviewerOnly, isTestView, intl, attributeMatches, attributeLookup.clear]);

  // prettier-ignore
  const {
    items, actions, filteredItemsCount, collectionProps, filterProps, paginationProps,
  } = useLocaleCollection(filteredDocumentList, {
    filtering: {
      empty: emptyState,
      noMatch: <TableNoMatchState onClearFilter={() => actions.setFiltering('')} />,
    },
    pagination: { pageSize: preferences.pageSize },
    sorting: { defaultState: { sortingColumn: DEFAULT_SORT_COLUMN, isDescending: true } },
    selection: {
      keepSelection: false,
      trackBy: UNIQUE_TRACK_ID,
    },
  });

  useEffect(() => {
    if (!isDocumentsListLoading) {
      logger.debug('setting documents list', documents);
      setDocumentList(mapDocumentsAttributes(documents as unknown as { ObjectKey: string }[]) as MappedDocument[]);
    } else {
      logger.debug('documents list is loading');
    }
  }, [isDocumentsListLoading, documents]);

  useEffect(() => {
    logger.debug('setting selected items', collectionProps.selectedItems);
    setSelectedItems([...(collectionProps.selectedItems ?? [])] as unknown as Document[]);
  }, [collectionProps.selectedItems]);

  const handleDeleteConfirm = async () => {
    const objectKeys = (collectionProps.selectedItems as MappedDocument[]).map((item) => item.objectKey);
    logger.debug('Deleting documents', objectKeys);

    setIsDeleteLoading(true);
    try {
      const result = await deleteDocuments(objectKeys);
      logger.debug('Delete result', result);

      // Close the modal
      setIsDeleteModalVisible(false);

      // Clear selection after deletion
      actions.setSelectedItems([]);
    } finally {
      setIsDeleteLoading(false);
    }
  };

  // Reprocess, from the dialog, which closes when every document was queued and
  // otherwise lists each document's result.
  const handleReprocessConfirm = async (version?: string, revision?: number, startStep?: string) => {
    const objectKeys = (collectionProps.selectedItems as MappedDocument[]).map((item) => item.objectKey);
    logger.debug('Reprocessing documents', objectKeys, 'with version', version, 'r', revision, 'from', startStep);

    setIsReprocessLoading(true);
    try {
      const results = await reprocessDocuments(objectKeys, version, revision, startStep);
      logger.debug('Reprocess result', results);
      // The request failed (it reports why): the selection stays for another try.
      if (results === false) return null;

      // Clear selection after reprocessing
      actions.setSelectedItems([]);
      return results;
    } finally {
      setIsReprocessLoading(false);
    }
  };

  const handleAbortConfirm = async (abortableItems: { objectKey: string; objectStatus?: string }[]) => {
    const objectKeys = abortableItems.map((item) => item.objectKey);
    logger.debug('Aborting workflows', objectKeys);

    setIsAbortLoading(true);
    try {
      const result = await abortWorkflows(objectKeys);
      logger.debug('Abort result', result);

      // Close the modal
      setIsAbortModalVisible(false);

      // Clear selection after aborting
      actions.setSelectedItems([]);
    } finally {
      setIsAbortLoading(false);
    }
  };

  const handleClaimReview = async () => {
    const client = generateClient();
    setReviewRefusal(null);
    const { claimed, failures, navigateTo } = await claimSelectedReviews(
      (collectionProps.selectedItems ?? []) as MappedDocument[],
      async (objectKey) => {
        const result = await client.graphql({ query: claimReview, variables: { objectKey } });
        logger.debug('Claimed review for', objectKey, result);
        return (result as { data: { claimReview: ClaimedReview } }).data.claimReview;
      },
    );
    if (failures.length) logger.error('Error claiming review', failures);

    // Update the claimed documents in the list immediately
    const byKey = new Map(claimed.map(({ objectKey, review }) => [objectKey, review]));
    setDocumentList((prevList) =>
      prevList.map((doc) => {
        const review = byKey.get(doc.objectKey);
        return review
          ? {
              ...doc,
              hitlReviewOwner: review.HITLReviewOwner,
              hitlReviewOwnerEmail: review.HITLReviewOwnerEmail,
              hitlStatus: review.HITLStatus,
            }
          : doc;
      }),
    );

    // Clear selection
    actions.setSelectedItems([]);
    if (failures.length) setReviewRefusal({ header: intl.formatMessage(messages.claimRefused), messages: failures });

    // If the one selected document was claimed, navigate to its details
    if (navigateTo) {
      logger.debug('Navigating to document details:', navigateTo);
      navigate(`/documents/${encodeURIComponent(navigateTo)}`);
    }
  };

  const handleReleaseReview = async () => {
    const client = generateClient();
    setReviewRefusal(null);
    const { released, failures } = await releaseSelectedReviews(
      (collectionProps.selectedItems ?? []) as MappedDocument[],
      async (objectKey) => {
        const result = await client.graphql({ query: releaseReview, variables: { objectKey } });
        logger.debug('Released review for', objectKey, result);
        return (result as { data: { releaseReview: ReleasedReview } }).data.releaseReview;
      },
    );
    if (failures.length) logger.error('Error releasing review', failures);

    // Update the released documents in the list immediately
    const byKey = new Map(released.map(({ objectKey, review }) => [objectKey, review]));
    setDocumentList((prevList) =>
      prevList.map((doc) => {
        const review = byKey.get(doc.objectKey);
        return review ? { ...doc, hitlReviewOwner: '', hitlReviewOwnerEmail: '', hitlStatus: review.HITLStatus } : doc;
      }),
    );

    // Clear selection
    actions.setSelectedItems([]);
    if (failures.length) setReviewRefusal({ header: intl.formatMessage(messages.releaseRefused), messages: failures });
  };

  /**
   * Bulk artifact export for the selected rows. List rows carry no Sections/Pages
   * (those only come from the getDocument detail query), so the selection is
   * hydrated first and then handed to the shared exporter.
   */
  const startBulkDownload = async (scope: ExportScope) => {
    const selected = (collectionProps.selectedItems ?? []) as MappedDocument[];
    if (selected.length === 0) return;

    const controller = new AbortController();
    setDownloadScope(scope);
    setDownloadErrors([]);
    setIsDownloadCancelling(false);
    setDownloadProgress({
      completed: 0,
      total: 1,
      currentFile: intl.formatMessage(messages.exportHydrating, { count: selected.length }),
      errors: [],
      documentsTotal: selected.length,
      documentsCompleted: 0,
    });
    setIsDownloadFinished(false);
    setIsDownloadInProgress(true);
    setDownloadAbortController(controller);

    try {
      const objectKeys = selected.map((item) => item.objectKey);

      // Hydration fans out one getDocument per row. It is chunked rather than
      // fired all at once so a 100-row selection does not become 100 simultaneous
      // API calls — the throttled failures would be invisible, since
      // getDocumentDetailsFromIds drops rejected fetches silently.
      const detailByKey = new Map<string, MappedDocument>();
      let hydrated = 0;
      for (let i = 0; i < objectKeys.length; i += HYDRATION_CHUNK_SIZE) {
        if (controller.signal.aborted) {
          throw new DOMException('Bulk export aborted', 'AbortError');
        }
        const chunk = objectKeys.slice(i, i + HYDRATION_CHUNK_SIZE);
        try {
          const details = await getDocumentDetailsFromIds(chunk);
          const mapped = mapDocumentsAttributes(details as unknown as { ObjectKey: string }[]) as MappedDocument[];
          mapped.forEach((doc) => detailByKey.set(doc.objectKey, doc));
        } catch (e) {
          // Recorded as a preflight error below via the missing-key check.
          logger.warn('Detail fetch failed for chunk', chunk, e);
        }
        hydrated += chunk.length;
        setDownloadProgress({
          completed: hydrated,
          total: objectKeys.length,
          currentFile: intl.formatMessage(messages.exportLoadingDetails),
          errors: [],
          documentsTotal: objectKeys.length,
          phase: 'preparing',
        });
      }

      // A row whose details never arrived can only contribute its attributes, so
      // it must be reported — otherwise the archive silently omits that
      // document's predictions while reporting a clean export.
      const preflightErrors: ExportErrorEntry[] = selected
        .filter((row) => !detailByKey.has(row.objectKey))
        .map((row) => ({
          // English on purpose: this entry is written into the archive's manifest.json.
          path: '(document details)',
          document: row.objectKey,
          message: 'Could not fetch document details — only document attributes were exported for this document',
        }));
      if (preflightErrors.length > 0) {
        logger.warn(
          'Hydration failed for documents',
          preflightErrors.map((e) => e.document),
        );
        setDownloadErrors(preflightErrors);
      }

      // Keep the table's ordering, falling back to the list row so a document
      // with a failed detail fetch still appears in the archive.
      const docs = selected.map((row) => detailByKey.get(row.objectKey) ?? row);

      const result = await exportDocuments(docs as unknown as Parameters<typeof exportDocuments>[0], settings, {
        scope,
        includePageImages: scope === 'all' ? includePageImages : false,
        includeSourceDocument: scope === 'all' ? includeSourceDocument : false,
        credentials: currentCredentials as Record<string, unknown>,
        signal: controller.signal,
        preflightErrors,
        onProgress: (p) => {
          setDownloadProgress(p);
          setDownloadErrors(p.errors);
        },
      });
      triggerBrowserDownload(result);
      setDownloadErrors(result.errors);
    } catch (err) {
      if ((err as Error)?.name === 'AbortError') {
        logger.info('Bulk document export cancelled by user');
      } else {
        logger.error('Bulk document export failed:', err);
        setErrorMessage(
          intl.formatMessage(messages.downloadFailed, { error: (err as Error).message || intl.formatMessage(messages.unknownError) }),
        );
      }
    } finally {
      setIsDownloadInProgress(false);
      setIsDownloadFinished(true);
      setIsDownloadCancelling(false);
      setDownloadAbortController(null);
    }
  };

  // Every bulk scope confirms first: the modal states how many documents are
  // included, warns on large selections, and offers the heavy-asset toggles.
  const handleDownloadSelected = (scope: ExportScope) => {
    const selectedCount = (collectionProps.selectedItems ?? []).length;
    if (selectedCount === 0) return;
    setDownloadDocumentCount(selectedCount);
    setPendingDownloadScope(scope);
  };

  const handleConfirmDownload = () => {
    const scope = pendingDownloadScope;
    setPendingDownloadScope(null);
    if (scope) void startBulkDownload(scope);
  };

  const handleOpenAddToTestSet = () => {
    const selected = (collectionProps.selectedItems ?? []) as MappedDocument[];
    setAddToTestSetMessage(null);
    setAddToTestSetDocuments(
      selected.map((item) => ({
        objectKey: item.objectKey,
        objectStatus: item.objectStatus,
        submitted: item.initialEventTime,
        evaluationStatus: item.evaluationStatus,
        configVersion: item.configVersion,
      })),
    );
  };

  const handleCloseDownloadProgress = () => {
    setIsDownloadFinished(false);
    setDownloadProgress(null);
    setDownloadScope(null);
  };

  const reviewMenu = buildReviewMenuItems({
    selected: (collectionProps.selectedItems ?? []) as MappedDocument[],
    currentUsername,
    isAdmin: !!isAdmin,
    isTestView,
    defaultQueueEnabled: reviewSettings.defaultQueueEnabled,
    show: { claim: !!canReview, release: !!isAdmin, skip: !!canReview, send: !!canReview },
    intl,
  });

  /** Reflect skipped or sent documents in the list without reloading it. */
  const patchRows = (results: BulkResultRow[], status: (r: BulkResultRow) => string | null) => {
    const changed = new Map(results.map((r) => [r.objectKey, status(r)] as const).filter(([, s]) => !!s));
    if (changed.size === 0) return;
    setDocumentList((prev) =>
      prev.map((doc) => {
        const next = changed.get(doc.objectKey);
        return next ? { ...doc, hitlStatus: next, hitlCompleted: isHitlReviewFinished(next) } : doc;
      }),
    );
    actions.setSelectedItems([]);
  };

  const onReviewAction = (id: string) => {
    if (id === 'skip-selected') setBulkSkip({ mode: 'SELECTED', keys: reviewMenu.skippable });
    else if (id === 'skip-profile') setBulkSkip({ mode: 'PROFILE', keys: [] });
    else if (id === 'send-selected') setSendKeys(reviewMenu.sendable);
  };

  return (
    <>
      {bulkSkip && (
        <BulkSkipModal
          mode={bulkSkip.mode}
          objectKeys={bulkSkip.keys}
          onDismiss={() => setBulkSkip(null)}
          onJobStarted={(jobId) => {
            setBulkSkip(null);
            setSuccessMessage(intl.formatMessage(messages.bulkSkipJobStarted));
            navigate(jobDetailPath(jobId));
          }}
          onFinished={(result) => {
            setBulkSkip(null);
            patchRows(result.results, (r) =>
              r.outcome === 'SKIPPED' ? (r.kind === 'queue' ? ReviewStatus.COMPLETE : LegacyHitlStatus.REVIEW_SKIPPED) : null,
            );
            setBulkResults({
              header: intl.formatMessage(messages.bulkSkipResults),
              counts: result.counts,
              results: result.results,
              exportName: `skip-all-reviews-${result.jobId ?? 'results'}`,
            });
          }}
        />
      )}
      {sendKeys && (
        <SendToReviewModal
          objectKeys={sendKeys}
          onDismiss={() => setSendKeys(null)}
          onDone={(result) => {
            setSendKeys(null);
            patchRows(result.results, (r) => (r.outcome === 'SENT' ? ReviewStatus.IN_REVIEW : null));
            setBulkResults({
              header: intl.formatMessage(messages.sendToReviewResults),
              counts: result.counts,
              results: result.results,
              exportName: 'send-to-review-results',
            });
          }}
        />
      )}
      {bulkResults && <BulkResultsModal {...bulkResults} onDismiss={() => setBulkResults(null)} />}
      {reviewRefusal && (
        <Alert type="error" dismissible onDismiss={() => setReviewRefusal(null)} header={reviewRefusal.header}>
          {reviewRefusal.messages.map((message) => (
            <div key={message}>{message}</div>
          ))}
        </Alert>
      )}
      {addToTestSetMessage && (
        <Alert type="success" dismissible onDismiss={() => setAddToTestSetMessage(null)}>
          {addToTestSetMessage}
        </Alert>
      )}
      <Table
        {...collectionProps}
        header={
          <DocumentsCommonHeader
            resourceName={intl.formatMessage(isTestView ? listTitleMessages.titleTest : listTitleMessages.title)}
            documents={documents}
            selectedItems={collectionProps.selectedItems}
            totalItems={filteredDocumentList}
            // Latest is capped, so on a capped load the plain "(N)" would read as
            // the whole partition. "(N+)" says the list is a prefix of it. Only
            // overridden when nothing is selected — the "(selected/total)" form
            // carries more useful information than the marker does.
            counter={
              latestTruncated && (collectionProps.selectedItems ?? []).length === 0 ? `(${filteredDocumentList.length}+)` : undefined
            }
            updateTools={() => setToolsOpen(true)}
            loading={isDocumentsListLoading}
            setIsLoading={setIsDocumentsListLoading}
            periodsToLoad={periodsToLoad}
            setPeriodsToLoad={setPeriodsToLoad}
            customDateRange={customDateRange}
            setCustomDateRange={setCustomDateRange}
            onCustomDateRange={() => setIsDateRangeModalVisible(true)}
            getDocumentDetailsFromIds={getDocumentDetailsFromIds}
            downloadToExcel={() => {
              const exportData = filteredDocumentList.map((item) => ({
                ...item,
                configVersion: formatConfigVersionText(item.configVersion, versions),
              }));
              exportToExcel(exportData, isTestView ? EXCEL_EXPORT_NAMES.test : EXCEL_EXPORT_NAMES.production);
            }}
            onDownloadSelected={handleDownloadSelected}
            isDownloadInProgress={isDownloadInProgress}
            onReprocess={canWrite ? () => setIsReprocessModalVisible(true) : null}
            onDelete={canWrite ? () => setIsDeleteModalVisible(true) : null}
            onAbort={canWrite ? () => setIsAbortModalVisible(true) : null}
            // Reprocessing or deleting a test run's documents would silently
            // invalidate the results scored against them (and the confidence
            // calibration derived from those results). Test Studio owns that
            // lifecycle — rerun or delete the run there instead.
            destructiveDisabledReason={isTestView ? intl.formatMessage(messages.testViewDestructiveDisabled) : null}
            onClaimReview={canReview ? handleClaimReview : null}
            onReleaseReview={isAdmin ? handleReleaseReview : null}
            reviewMenu={reviewMenu}
            onReviewAction={onReviewAction}
            // Admin only, by decision on #812. The add itself is authorized
            // server-side for Admin and Author, as it is from Test Studio. The
            // Test Studio view lists test-run copies, not documents to curate.
            onAddToTestSet={isAdmin && !isTestView ? handleOpenAddToTestSet : null}
            currentUsername={currentUsername}
          />
        }
        columnDefinitions={COLUMN_DEFINITIONS_MAIN(versions, documentView, canWorkReviewQueues, intl, linkConfiguration)}
        items={items}
        loading={isDocumentsListLoading}
        loadingText={intl.formatMessage(messages.loading)}
        selectionType="multi"
        ariaLabels={selectionLabels(intl)}
        filter={
          // Source first, then search: the segmented control chooses which set of
          // documents is in the table, and the text filter narrows within it.
          <SpaceBetween size="xs" direction="horizontal" alignItems="center">
            {/* The Test Studio source is for the roles that have Test Studio; the API
                returns an empty Test Studio view to everyone else. */}
            {hasTestStudio && (
              <DocumentViewSelector documentView={documentView} setDocumentView={setDocumentView} disabled={isDocumentsListLoading} />
            )}
            {/* TextFilter fills its container, and a horizontal SpaceBetween sizes
                children to their content — so it needs an explicit width here or it
                collapses to roughly half of what it had as the sole filter child. */}
            <div style={{ width: FILTER_WIDTH }}>
              <TextFilter
                {...filterProps}
                filteringAriaLabel={intl.formatMessage(messages.filterAriaLabel)}
                filteringPlaceholder={intl.formatMessage(messages.filterPlaceholder)}
                countText={filterCounterText(intl, filteredItemsCount ?? 0)}
              />
            </div>
            {canLookUpAttributes && (
              <AttributeFilter
                indexedKeys={attributeLookup.indexedKeys}
                keysLoading={attributeLookup.keysLoading}
                keysFailed={attributeLookup.keysFailed}
                onRetryKeys={attributeLookup.loadKeys}
                result={attributeLookup.result}
                loading={attributeLookup.loading}
                failed={attributeLookup.failed}
                onApply={attributeLookup.lookup}
                onClear={attributeLookup.clear}
                outsideCount={attributeMatchesOutside}
                disabled={isDocumentsListLoading}
              />
            )}
          </SpaceBetween>
        }
        wrapLines={preferences.wrapLines}
        pagination={<Pagination {...paginationProps} ariaLabels={paginationLabels} />}
        preferences={<DocumentsPreferences preferences={preferences} setPreferences={setPreferences as (prefs: unknown) => void} />}
        trackBy={UNIQUE_TRACK_ID}
        // Test Run is force-included in the test view rather than offered in
        // Preferences: the visibleContent preference is one shared localStorage
        // entry, so a column only meaningful in one view would otherwise need a
        // second entry to avoid an unselectable column in the other.
        visibleColumns={[KEY_COLUMN_ID, ...(isTestView ? [TEST_RUN_COLUMN_ID] : []), ...preferences.visibleContent].filter(
          (id, i, all) => all.indexOf(id) === i,
        )}
        resizableColumns
      />

      <DeleteDocumentModal
        visible={isDeleteModalVisible}
        onDismiss={() => setIsDeleteModalVisible(false)}
        onConfirm={handleDeleteConfirm}
        selectedItems={(collectionProps.selectedItems ?? []) as readonly { objectKey: string }[]}
        isLoading={isDeleteLoading}
      />

      <ReprocessDocumentModal
        visible={isReprocessModalVisible}
        onDismiss={() => setIsReprocessModalVisible(false)}
        onConfirm={handleReprocessConfirm}
        selectedItems={collectionProps.selectedItems}
        isLoading={isReprocessLoading}
      />

      <AbortWorkflowModal
        visible={isAbortModalVisible}
        onDismiss={() => setIsAbortModalVisible(false)}
        onConfirm={handleAbortConfirm}
        selectedItems={collectionProps.selectedItems}
        isLoading={isAbortLoading}
      />

      {addToTestSetDocuments ? (
        <AddProcessedDocumentsModal
          visible
          testSet={null}
          preselected={addToTestSetDocuments}
          onDismiss={() => setAddToTestSetDocuments(null)}
          onSubmitted={({ message }) => {
            setAddToTestSetDocuments(null);
            setAddToTestSetMessage(message);
          }}
        />
      ) : null}

      <DownloadOptionsModal
        visible={pendingDownloadScope !== null}
        scope={pendingDownloadScope ?? 'all'}
        documentCount={downloadDocumentCount}
        includePageImages={includePageImages}
        includeSourceDocument={includeSourceDocument}
        onIncludePageImagesChange={setIncludePageImages}
        onIncludeSourceDocumentChange={setIncludeSourceDocument}
        onConfirm={handleConfirmDownload}
        onDismiss={() => setPendingDownloadScope(null)}
      />

      <DownloadProgressModal
        visible={(isDownloadInProgress || isDownloadFinished) && downloadScope !== null}
        progress={downloadProgress}
        errors={downloadErrors}
        isFinished={isDownloadFinished}
        isCancelling={isDownloadCancelling}
        onCancel={() => {
          setIsDownloadCancelling(true);
          downloadAbortController?.abort();
        }}
        onClose={handleCloseDownloadProgress}
      />

      <DateRangeModal
        visible={isDateRangeModalVisible}
        onDismiss={() => setIsDateRangeModalVisible(false)}
        onApply={(dateRange: DateRange) => {
          setIsDateRangeModalVisible(false);
          setCustomDateRange(dateRange);
          localStorage.setItem('customDateRange', JSON.stringify(dateRange));
        }}
      />
    </>
  );
};

export default DocumentList;
