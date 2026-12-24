// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// One production queue: its progress and every item in it, with the Annotator each
// one is assigned to. An Admin (Review Studio › Review Management) selects items to assign,
// unassign or move several at once, or uses ⋮ on a row. An Annotator listed on the
// queue (Home › Queues) claims items — one, the selected ones, or the next one —
// which assigns them to the caller in Home › Tasks. Edit opens an item's
// edit screen without changing its assignment (read-only unless it is yours). An Admin
// also sees the routing rules, in every configuration profile, that send documents here.
import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router';
import { ConsoleLogger } from 'aws-amplify/utils';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import {
  Alert,
  Box,
  Button,
  ButtonDropdown,
  Container,
  ContentLayout,
  Header,
  KeyValuePairs,
  SpaceBetween,
} from '@cloudscape-design/components';
import type { ButtonDropdownProps } from '@cloudscape-design/components';

import type { ReviewItem, ReviewQueueDefinition, ReviewQueueHealth, ReviewQueueSummary } from '../../graphql/generated/operation-types';
import useAppContext from '../../contexts/app';
import usePolling from '../../hooks/use-polling';
import { useOptionalReviewWork } from '../../hooks/use-review-work';
import useUserRole from '../../hooks/use-user-role';
import { describeApiError, isRefusedPageToken } from '../../hooks/utils/graphql-error';
import { useFormatters } from '../../i18n/format';
import { formatDateTime, formatRelativeTime, relativeTimeMessages } from '../../utils/date-time';
import ListRestartAlert from '../common/ListRestartAlert';
import QueueAnnotatorsTable, { queueAnnotatorRows } from './QueueAnnotatorsTable';
import QueueProgress from './QueueProgress';
import { QueueReferencesContainer } from './QueueReferences';
import useQueueReferences from './use-queue-references';
import useSavedQueueDefinitions from './use-saved-queue-definitions';
import WorkItemsTable from './WorkItemsTable';
import useSupervisorActions, { isAssignable, isRemovable, isSupervisorAction, isUnassignable } from './use-supervisor-actions';
import useWorkItemActions from './use-work-item-actions';
import { QueueItemState } from '../common/review-status';
import { claimItem, claimNextItem, fetchMyReviewQueues, fetchQueueItems, fetchQueuesOverview, itemName } from './review-api';
import QueueDefinitionModal from './QueueDefinitionModal';
import { listAnnotatorEmails, listReviewQueues } from './reviewer-assignment';
import { fromReviewItem, workItemKinds, workItemView } from './work-items';
import BulkSkipModal from '../review-bulk/BulkSkipModal';
import type { BulkSkipMode } from '../review-bulk/BulkSkipModal';
import BulkResultsModal from '../review-bulk/BulkResultsModal';
import { isSkippableQueueItem } from '../review-bulk/review-menu-items';
import { actionReasonMessages } from '../document-actions/action-reasons';
import { jobDetailPath } from '../../routes/constants';
import type { WorkItem } from './work-items';

const logger = new ConsoleLogger('ReviewQueuePage');
const POLL_MS = 20_000;
const PAGE = 100;

/** Why claimNextReviewItem claimed nothing, keyed by the reason code it returns. */
const claimNextReasons = defineMessages<Record<'EMPTY' | 'CONTENDED' | 'CAP_REACHED', NoMessageValues>>({
  EMPTY: {
    id: 'reviewQueues.queuePage.claimNext.empty',
    defaultMessage: 'No item in this queue is waiting to be claimed.',
    description: "Error after an Annotator chose Next item on a review queue's page and no item of the queue was waiting.",
  },
  CONTENDED: {
    id: 'reviewQueues.queuePage.claimNext.contended',
    defaultMessage: 'Other Annotators claimed the waiting items first. Try again.',
    description: "Error after an Annotator chose Next item on a review queue's page and other Annotators claimed every waiting item first.",
  },
  CAP_REACHED: {
    id: 'reviewQueues.queuePage.claimNext.capReached',
    defaultMessage: 'You hold as many items from this queue as you may. Finish or release one first.',
    description:
      "Error after an Annotator chose Next item on a review queue's page while already holding as many of the queue's items as it allows one person.",
  },
});
type ClaimNextReason = keyof typeof claimNextReasons;
const isClaimNextReason = (code: string): code is ClaimNextReason => Object.hasOwn(claimNextReasons, code);

const messages = defineMessages<{
  moreActions: NoMessageValues;
  queueGroup: NoMessageValues;
  move: NoMessageValues;
  noOtherQueue: NoMessageValues;
  selectToMove: NoMessageValues;
  removeFromQueue: NoMessageValues;
  selectToRemove: NoMessageValues;
  skipGroup: NoMessageValues;
  skipAllReviews: NoMessageValues;
  skipByProfile: NoMessageValues;
  adminDescription: NoMessageValues;
  skipJobStarted: NoMessageValues;
  skipResultsHeader: NoMessageValues;
  claimNextNone: NoMessageValues;
  claimed: { readonly name: string };
  claimedCount: { readonly count: number };
  claimFailed: { readonly count: number; readonly failures: string };
  claimItemAction: NoMessageValues;
  claimNextItemAction: NoMessageValues;
  claim: NoMessageValues;
  claimAssignedToYou: NoMessageValues;
  claimAssignedTo: { readonly annotator: string };
  claimNotWaiting: NoMessageValues;
  defaultDescription: NoMessageValues;
  settings: NoMessageValues;
  refresh: NoMessageValues;
  stale: NoMessageValues;
  loadError: NoMessageValues;
  loadQueueAction: NoMessageValues;
  retry: NoMessageValues;
  progressDescription: NoMessageValues;
  keyMetrics: NoMessageValues;
  metricPending: NoMessageValues;
  metricAssigned: NoMessageValues;
  metricAssignedToYou: NoMessageValues;
  metricOldestWaiting: NoMessageValues;
  metricInProgress: NoMessageValues;
  metricAnnotators: NoMessageValues;
  metricPriority: NoMessageValues;
  notListed: NoMessageValues;
  notDefined: NoMessageValues;
  loading: NoMessageValues;
  documentsTitle: NoMessageValues;
  casesTitle: NoMessageValues;
  documentsAndCasesTitle: NoMessageValues;
  selectWaiting: NoMessageValues;
  assignTo: NoMessageValues;
  selectAssigned: NoMessageValues;
  unassign: NoMessageValues;
  nextItem: NoMessageValues;
  annotatorDescription: NoMessageValues;
  loadMore: NoMessageValues;
  loadMoreItemsAction: NoMessageValues;
  saved: { readonly name: string };
}>({
  moreActions: {
    id: 'reviewQueues.queuePage.moreActions',
    defaultMessage: 'More actions',
    description: "Menu button in the header of a review queue's Items table, holding the queue and skip actions for the selected items.",
  },
  queueGroup: {
    id: 'reviewQueues.queuePage.queueGroup',
    defaultMessage: 'Queue',
    description: 'Group heading in the More actions menu of a review queue: moving or removing the selected items.',
  },
  move: {
    id: 'reviewQueues.queuePage.move',
    defaultMessage: 'Move…',
    description:
      'More actions item that moves the selected items to another review queue (opens a dialog). The count of selected items is appended in parentheses.',
  },
  noOtherQueue: {
    id: 'reviewQueues.queuePage.noOtherQueue',
    defaultMessage: 'There is no other queue',
    description: 'Why the Move… item is disabled: there is no other review queue to move items to.',
  },
  selectToMove: {
    id: 'reviewQueues.queuePage.selectToMove',
    defaultMessage: 'Select items to move',
    description: 'Why the Move… item is disabled: no item is selected.',
  },
  removeFromQueue: {
    id: 'reviewQueues.queuePage.removeFromQueue',
    defaultMessage: 'Skip review…',
    description:
      'More actions item that skips the review of the selected items (Skip review, opens a dialog): they complete with their machine results, not reviewed. The count of items whose review can be skipped is appended in parentheses.',
  },
  selectToRemove: {
    id: 'reviewQueues.queuePage.selectToRemove',
    defaultMessage: 'Select items waiting for review or assigned',
    description: 'Why the Skip review… item is disabled: no selected item is waiting for review or assigned.',
  },
  skipGroup: {
    id: 'reviewQueues.queuePage.skipGroup',
    defaultMessage: 'Skip reviews',
    description: 'Group heading in the More actions menu of a review queue: skipping the reviews of documents.',
  },
  skipAllReviews: {
    id: 'reviewQueues.queuePage.skipAllReviews',
    defaultMessage: 'Skip All Reviews',
    description: 'More actions item that skips all reviews of the selected items. The count of skippable items is appended in parentheses.',
  },
  skipByProfile: {
    id: 'reviewQueues.queuePage.skipByProfile',
    defaultMessage: 'Skip All Reviews by profile…',
    description: 'More actions item that opens the dialog to skip all reviews of the documents matching a profile (filters).',
  },
  adminDescription: {
    id: 'reviewQueues.queuePage.adminDescription',
    defaultMessage:
      'Select items to assign them to an Annotator or unassign them. More actions moves them to another queue or skips their reviews. Edit opens an item without changing its assignment.',
    description:
      'Description under the Items table header of a review queue, for an Admin. "More actions" and "Edit" name the table\'s menu and row action.',
  },
  skipJobStarted: {
    id: 'reviewQueues.queuePage.skipJobStarted',
    defaultMessage: 'Skip All Reviews is running as a background job.',
    description: 'Success notification when a bulk Skip All Reviews started as a background job; the page then opens the job.',
  },
  skipResultsHeader: {
    id: 'reviewQueues.queuePage.skipResultsHeader',
    defaultMessage: 'Skip All Reviews results',
    description: 'Header of the dialog listing the per-document outcomes of a bulk Skip All Reviews that ran inline.',
  },
  claimNextNone: {
    id: 'reviewQueues.queuePage.claimNext.none',
    defaultMessage: 'No item was claimed.',
    description:
      "Error after an Annotator chose Next item on a review queue's page and the server claimed nothing, for a reason the page does not know.",
  },
  claimed: {
    id: 'reviewQueues.queuePage.claimed',
    defaultMessage: 'Claimed {name}. Work it in Home › Tasks.',
    description:
      'Notice after an Annotator claimed one review item, or the next one, on a queue\'s page. {name} is its file name. "Home › Tasks" is the page path where the Annotator works the items they hold.',
  },
  claimedCount: {
    id: 'reviewQueues.queuePage.claimedCount',
    defaultMessage: 'Claimed {count, plural, one {# item. Work it} other {# items. Work them}} in Home › Tasks.',
    description:
      'Notice after an Annotator claimed several selected review items on a queue\'s page. {count} is how many of them were claimed. "Home › Tasks" is the page path where the Annotator works the items they hold.',
  },
  claimFailed: {
    id: 'reviewQueues.queuePage.claimFailed',
    defaultMessage: "Couldn't claim {count, plural, one {# item} other {# items}}: {failures}",
    description:
      "Error after an Annotator claimed review items on a queue's page and some failed. {count} is how many failed; {failures} lists each one as its file name followed by the reason in parentheses, separated by semicolons.",
  },
  claimItemAction: {
    id: 'reviewQueues.queuePage.claimItemAction',
    defaultMessage: 'claim it',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when one review item cannot be claimed on a queue\'s page; "it" is the item.',
  },
  claimNextItemAction: {
    id: 'reviewQueues.queuePage.claimNextItemAction',
    defaultMessage: 'claim the next item',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when Next item, on a queue\'s page, cannot claim an item.',
  },
  claim: {
    id: 'reviewQueues.queuePage.claim',
    defaultMessage: 'Claim',
    description:
      "Button above an Annotator's view of a review queue's Documents table, and item of a row's menu, that assigns the items to the Annotator. The count of selected items waiting for review is appended to the button in parentheses.",
  },
  claimAssignedToYou: {
    id: 'reviewQueues.queuePage.claimAssignedToYou',
    defaultMessage: 'This item is assigned to you',
    description: "Why the Claim item of a review item's row menu is disabled: the reader already holds the item.",
  },
  claimAssignedTo: {
    id: 'reviewQueues.queuePage.claimAssignedTo',
    defaultMessage: 'Assigned to {annotator}',
    description:
      "Why the Claim item of a review item's row menu is disabled: another person holds it. {annotator} is that Annotator's e-mail address, or the Documents table's word for the reader (You) when it is theirs but not yet claimed.",
  },
  claimNotWaiting: {
    id: 'reviewQueues.queuePage.claimNotWaiting',
    defaultMessage: 'This item is not waiting for review',
    description: "Why the Claim item of a review item's row menu is disabled: the item is not waiting in its queue.",
  },
  defaultDescription: {
    id: 'reviewQueues.queuePage.defaultDescription',
    defaultMessage: 'Production review queue.',
    description: "Description under a production review queue's name on its page, when the queue has no description of its own.",
  },
  settings: {
    id: 'reviewQueues.queuePage.settings',
    defaultMessage: 'Settings',
    description: "Button on a review queue's page that opens the queue's Settings dialog. Admin only.",
  },
  refresh: {
    id: 'reviewQueues.queuePage.refresh',
    defaultMessage: 'Refresh',
    description: "Button on a review queue's page that reloads the queue, and its screen-reader label.",
  },
  stale: {
    id: 'reviewQueues.queuePage.stale',
    defaultMessage: 'Showing the last loaded queue',
    description:
      "Header of the warning on a review queue's page when reloading the queue failed and the items loaded before are still shown.",
  },
  loadError: {
    id: 'reviewQueues.queuePage.loadError',
    defaultMessage: "Couldn't load this queue",
    description: "Header of the error on a review queue's page when the queue could not be loaded at all.",
  },
  loadQueueAction: {
    id: 'reviewQueues.queuePage.loadQueueAction',
    defaultMessage: 'load this queue',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when a review queue\'s page cannot load the queue.',
  },
  retry: {
    id: 'reviewQueues.queuePage.retry',
    defaultMessage: 'Retry',
    description: "Button of the load warning or error on a review queue's page that loads the queue again.",
  },
  progressDescription: {
    id: 'reviewQueues.queuePage.progressDescription',
    defaultMessage: "The share of this queue's documents an Annotator is working on",
    description: "Description under the Queue Progress bar of a production review queue's page. Annotator is a user role.",
  },
  keyMetrics: {
    id: 'reviewQueues.queuePage.keyMetrics',
    defaultMessage: 'Key Metrics',
    description: "Heading of the panel of counts on a review queue's page.",
  },
  metricPending: {
    id: 'reviewQueues.queuePage.metric.pending',
    defaultMessage: 'Pending',
    description: "Label in the Key Metrics of a review queue's page: how many of its items no one is assigned to yet.",
  },
  metricAssigned: {
    id: 'reviewQueues.queuePage.metric.assigned',
    defaultMessage: 'Assigned',
    description: "Label in the Key Metrics of a review queue's page: how many of its items are assigned to an Annotator.",
  },
  metricAssignedToYou: {
    id: 'reviewQueues.queuePage.metric.assignedToYou',
    defaultMessage: 'Assigned to you',
    description: "Label in the Key Metrics of a review queue's page, for an Annotator: how many of its items the reader holds.",
  },
  metricOldestWaiting: {
    id: 'reviewQueues.queuePage.metric.oldestWaiting',
    defaultMessage: 'Oldest waiting',
    description:
      "Label in the Key Metrics of a review queue's page, for an Annotator: how long ago the item waiting longest entered the queue.",
  },
  metricInProgress: {
    id: 'reviewQueues.queuePage.metric.inProgress',
    defaultMessage: 'In Progress',
    description: "Label in the Key Metrics of a review queue's page, for an Admin: how many of its items an Annotator has started.",
  },
  metricAnnotators: {
    id: 'reviewQueues.queuePage.metric.annotators',
    defaultMessage: 'Annotators',
    description:
      "Label in the Key Metrics of a review queue's page, for an Admin: how many Annotators the queue lists. Annotator is a user role.",
  },
  metricPriority: {
    id: 'reviewQueues.queuePage.metric.priority',
    defaultMessage: 'Priority',
    description: "Label in the Key Metrics of a review queue's page, for an Admin: the queue's priority number.",
  },
  notListed: {
    id: 'reviewQueues.queuePage.notListed',
    defaultMessage: 'This queue does not list you as an Annotator.',
    description: "Shown in the Key Metrics of a review queue's page when the reader is not one of the queue's Annotators.",
  },
  notDefined: {
    id: 'reviewQueues.queuePage.notDefined',
    defaultMessage: 'This queue is not defined in Review Management.',
    description:
      'Shown in the Key Metrics of a review queue\'s page, for an Admin, when the queue has no definition. "Review Management" names the Review Studio page that lists the queues.',
  },
  loading: {
    id: 'reviewQueues.queuePage.loading',
    defaultMessage: 'Loading…',
    description: "Shown in the Key Metrics of a review queue's page while the queue loads.",
  },
  documentsTitle: {
    id: 'reviewQueues.queuePage.documentsTitle',
    defaultMessage: 'Documents',
    description: "Title of a review queue's table of documents, on the queue's page, while it lists documents only (or nothing).",
  },
  casesTitle: {
    id: 'reviewQueues.queuePage.casesTitle',
    defaultMessage: 'Cases',
    description:
      "Title of a review queue's table of items, on the queue's page, when every item is about a workflow case: one business process a workflow runs, such as a loan application.",
  },
  documentsAndCasesTitle: {
    id: 'reviewQueues.queuePage.documentsAndCasesTitle',
    defaultMessage: 'Documents and cases',
    description: "Title of a review queue's table of items, on the queue's page, when it lists documents and workflow cases.",
  },
  selectWaiting: {
    id: 'reviewQueues.queuePage.selectWaiting',
    defaultMessage: 'Select items waiting for review',
    description: "Tooltip of the disabled Assign to… or Claim button above a review queue's Documents table: select items first.",
  },
  assignTo: {
    id: 'reviewQueues.queuePage.assignTo',
    defaultMessage: 'Assign to…',
    description:
      "Button above an Admin's view of a review queue's Documents table that assigns the selected items to an Annotator (opens a dialog). The count of assignable items is appended in parentheses.",
  },
  selectAssigned: {
    id: 'reviewQueues.queuePage.selectAssigned',
    defaultMessage: 'Select assigned items',
    description: "Tooltip of the disabled Unassign button above a review queue's Documents table: select assigned items first.",
  },
  unassign: {
    id: 'reviewQueues.queuePage.unassign',
    defaultMessage: 'Unassign',
    description:
      "Button above an Admin's view of a review queue's Documents table that takes the selected items back from their Annotators (opens a dialog). The count of assigned items is appended in parentheses.",
  },
  nextItem: {
    id: 'reviewQueues.queuePage.nextItem',
    defaultMessage: 'Next item',
    description: "Button above an Annotator's view of a review queue's Documents table that claims the queue's next waiting item.",
  },
  annotatorDescription: {
    id: 'reviewQueues.queuePage.annotatorDescription',
    defaultMessage:
      'Open any item to view it. Claim an item waiting for review to work it in Home › Tasks, or choose Next item to claim the next one.',
    description:
      'Description under the Documents table header of a review queue, for an Annotator. "Claim" and "Next item" name the buttons above the table; "Home › Tasks" is the page path where the Annotator works the items they hold.',
  },
  loadMore: {
    id: 'reviewQueues.queuePage.loadMore',
    defaultMessage: 'Load more',
    description: "Button under a review queue's Documents table that loads its next page of items.",
  },
  loadMoreItemsAction: {
    id: 'reviewQueues.queuePage.loadMoreItemsAction',
    defaultMessage: 'load more items',
    description:
      'Action phrase completing an API error sentence ("Failed to …: <error>" / "You do not have permission to …") when Load more, under a queue\'s Documents table, cannot load the next page of items.',
  },
  saved: {
    id: 'reviewQueues.queuePage.saved',
    defaultMessage: 'Saved the queue {name}.',
    description: "Notice after an Admin saved a review queue's settings from its page. {name} is the queue's name, as stored.",
  },
});

const isClaimable = (item: ReviewItem): boolean => item.state === QueueItemState.OPEN;

/** The columns the Documents table offers, in order; the row Actions menu follows them. */
// Annotator: who each document is assigned to (sortable), so a queue's work can be read by person.
const ITEM_COLUMNS = ['document', 'source', 'queue', 'priority', 'age', 'reason', 'state', 'owner'] as const;
/** The columns shown until the user changes them in the table's settings; the others are offered there. */
const DEFAULT_VISIBLE_ITEM_COLUMNS = ['document', 'queue', 'reason', 'state', 'owner'] as const;
/** The browser storage key of the Documents table's settings. */
const ITEM_PREFERENCES_KEY = 'review-queue-items-preferences';
/** The table's title, for what it lists. */
const ITEMS_TITLES = {
  documents: messages.documentsTitle,
  cases: messages.casesTitle,
  both: messages.documentsAndCasesTitle,
} as const;

interface ReviewQueuePageProps {
  /** Told the queue's name whenever it loads or is saved (for the breadcrumbs). */
  onName?: (name: string) => void;
}

const ReviewQueuePage = ({ onName }: ReviewQueuePageProps): React.JSX.Element => {
  // The router has already decoded the queue id once.
  const { queue: queueId = '' } = useParams();
  const intl = useIntl();
  const { locale } = useFormatters();
  const { setErrorMessage, setSuccessMessage } = useAppContext();
  const { isAdmin, canReview, loading: roleLoading } = useUserRole();
  const navigate = useNavigate();
  // Bulk Skip All Reviews from the queue: the open dialog, and the last inline results.
  const [bulkSkip, setBulkSkip] = useState<{ mode: BulkSkipMode; keys: string[] } | null>(null);
  const [bulkResults, setBulkResults] = useState<{
    counts: { outcome: string; count: number }[];
    results: { objectKey: string; outcome: string; kind?: string | null; detail?: string | null }[];
    jobId?: string | null;
  } | null>(null);
  const reviewWork = useOptionalReviewWork();
  const [mySummary, setMySummary] = useState<ReviewQueueSummary | null>(null);
  const [claiming, setClaiming] = useState<string | null>(null);
  const [definitions, setDefinitions] = useState<ReviewQueueDefinition[]>([]);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [annotators, setAnnotators] = useState<string[] | null>(null);
  const [health, setHealth] = useState<ReviewQueueHealth | null>(null);
  const [selected, setSelected] = useState<WorkItem[]>([]);
  const [items, setItems] = useState<WorkItem[] | null>(null);
  const [nextToken, setNextToken] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  // How many reads the user started (a Refresh or a load after an action) are running.
  // Load more is off while one is, since it would supersede Load more's page; a poll
  // read does not hold Load more back, because Load more supersedes the poll instead.
  const userReads = useRef(0);
  const [userReading, setUserReading] = useState(false);
  // The server refused the token for the next page (BAD_CURSOR): the items already
  // shown stay, and the list can be loaded again from the start.
  const [tokenRefused, setTokenRefused] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  // How many pages of this queue the list shows. Load more adds one. A load the user
  // asks for (Refresh, or one after an action) reads that many again; the poll reads
  // the first page only and keeps the later pages as they were, so neither undoes
  // Load more or drops a selection on a later page, and the poll's cost does not grow
  // with how far the user paged.
  const pagesShown = useRef<{ queue: string; pages: number }>({ queue: queueId, pages: 1 });
  // The first page's item ids as last read, so a poll knows which shown items it replaces.
  const firstPageIds = useRef<Set<string>>(new Set());
  // A poll tick is skipped while any load runs, and only the latest load started applies
  // its result, so an older, slower read cannot put the list back.
  const loadsInFlight = useRef(0);
  const loadSeq = useRef(0);
  // Another queue starts from one page, and from no first page read yet.
  useEffect(() => {
    if (pagesShown.current.queue !== queueId) pagesShown.current = { queue: queueId, pages: 1 };
    firstPageIds.current = new Set();
  }, [queueId]);

  const savedDefinitions = useSavedQueueDefinitions();
  // The routing rules that name this queue: an Admin's to read, once per queue and on Refresh.
  const references = useQueueReferences(isAdmin ? queueId : null);

  /** The queue definitions and health are Admin-only; an Annotator reads its own summary of the queue. */
  const loadContext = useCallback(async () => {
    if (isAdmin) {
      const [defs, ov] = await Promise.all([
        listReviewQueues(),
        fetchQueuesOverview().catch((err: unknown) => {
          logger.warn('getReviewQueuesOverview failed', err);
          return null;
        }),
      ]);
      setDefinitions(savedDefinitions.apply(defs));
      setHealth(ov?.queues.find((q) => q.summary.name === queueId) ?? null);
      return;
    }
    const mine = await fetchMyReviewQueues(1).catch((err: unknown) => {
      logger.warn('getMyReviewQueues failed', err);
      return null;
    });
    if (mine) setMySummary(mine.queues.find((q) => q.name === queueId) ?? null);
  }, [isAdmin, queueId, savedDefinitions]);

  // How the list is read. Four refs work together: `pagesShown` is how many pages the list
  // shows (Load more adds one, a full read records what it read); `firstPageIds` is the
  // first page as last read, so a poll knows which rows it replaces; `loadsInFlight` and
  // `loadSeq` let only the latest read apply its result and keep a poll from overlapping
  // another read; `userReads` counts the reads the user started, which hold Load more
  // back. The invariant: the rows shown are the first page as last read, followed by the
  // later pages as last read, and `nextToken` resumes after the last of them.
  const readQueue = useCallback(
    async (mode: 'all' | 'poll') => {
      if (roleLoading) return;
      const seq = ++loadSeq.current;
      loadsInFlight.current += 1;
      if (mode === 'all') {
        userReads.current += 1;
        setUserReading(true);
      }
      const toWork = fromReviewItem(isAdmin ? 'review' : 'queues');
      try {
        const [first] = await Promise.all([fetchQueueItems({ queueName: queueId, claimable: false, limit: PAGE }), loadContext()]);
        if (seq !== loadSeq.current) return;
        const pages = pagesShown.current.queue === queueId ? pagesShown.current.pages : 1;
        const firstItems = first.items.map(toWork);
        const previousFirst = firstPageIds.current;
        firstPageIds.current = new Set(firstItems.map((i) => i.id));
        // A poll with no token falls through to the full read below: the first page is
        // the whole queue in the caller's scope now, so the later pages shown are gone,
        // the list is just this page, and the page count is reset to the one page read.
        if (mode === 'poll' && pages > 1 && first.nextToken != null) {
          // Replace the first page and keep the later pages, and their token, as shown.
          // A refused-token prompt (Load from the start) is left up too: a poll showing more
          // than the first page does not clear it, while a single-page poll re-reads and
          // clears it by itself.
          const fresh = firstPageIds.current;
          // A later page's item stays. One of the old first page stays if it is still
          // there, or if it now sorts at or after the last item of the first page read: an item
          // that sorts earlier (a moved or released item keeps its enqueue time) can push
          // it onto page 2, which the poll does not read. An old first-page item that
          // would still sort within the first page and is missing from it has left the
          // queue, so it is dropped. The comparison is at-or-after on purpose: on an equal
          // enqueue time the server orders by a hash of the key, which the client cannot
          // compute, so keeping the item until the next Refresh is the recoverable choice.
          // That retention is unconditional: once kept, the item is no longer on the first
          // page read, so later polls keep it too, and only a Refresh re-reads it.
          // The server's token, not the page's length, says whether there is a page 2:
          // a scoped caller's page can be short, or empty, and still have one.
          // (This branch runs only when there is one.) An empty first page with a token
          // says nothing about the items shown, so they all stay.
          const lastAt = firstItems.at(-1)?.enqueuedAt ?? null;
          const pushedOff = (item: WorkItem) => lastAt == null || (item.enqueuedAt != null && item.enqueuedAt >= lastAt);
          // `fresh.has` matters only to the selection: the row filter below has already
          // set aside the rows of the fresh first page.
          const stays = (item: WorkItem) => fresh.has(item.id) || !previousFirst.has(item.id) || pushedOff(item);
          setItems((prev) => [...firstItems, ...(prev ?? []).filter((i) => !fresh.has(i.id) && stays(i))]);
          setSelected((prev) => prev.filter((sel) => stays(sel)));
          setError(null);
          return;
        }
        let page = first;
        const read = [...firstItems];
        let refused = false;
        let readPages = 1;
        for (let shown = 1; shown < pages && page.nextToken; shown += 1) {
          try {
            page = await fetchQueueItems({ queueName: queueId, claimable: false, limit: PAGE, nextToken: page.nextToken });
          } catch (err) {
            // The same path as Load more's: keep what was read and offer to load from the start.
            if (!isRefusedPageToken(err)) throw err;
            refused = true;
            break;
          }
          if (seq !== loadSeq.current) return;
          read.push(...page.items.map(toWork));
          readPages += 1;
        }
        // The pages actually read: fewer than were shown when the queue has shrunk, so
        // a later poll judges page 2 by what is on screen now.
        pagesShown.current = { queue: queueId, pages: readPages };
        setItems(read);
        setSelected((prev) => prev.filter((sel) => read.some((i) => i.id === sel.id)));
        setNextToken(refused ? null : (page.nextToken ?? null));
        setTokenRefused(refused);
        setError(null);
      } catch (err) {
        if (seq !== loadSeq.current) return;
        logger.error('queue load failed', err);
        setError(err);
      } finally {
        loadsInFlight.current -= 1;
        if (mode === 'all') {
          userReads.current -= 1;
          if (userReads.current === 0) setUserReading(false);
        }
      }
    },
    [queueId, roleLoading, loadContext],
  );

  /** A load the user asked for, or one after an action: every page shown is read again. */
  const load = useCallback(() => readQueue('all'), [readQueue]);
  /** The poll: the first page only, and never while another load runs. */
  const poll = useCallback(async () => {
    if (loadsInFlight.current > 0) return;
    await readQueue('poll');
  }, [readQueue]);

  usePolling(poll, { enabled: !roleLoading, intervalMs: POLL_MS, immediate: true });

  const definition = useMemo(() => definitions.find((d) => d.id === queueId) ?? null, [definitions, queueId]);
  // The last definition this queue was read with, which the Settings dialog edits. A
  // refresh that briefly returns none must not close the dialog (and lose what was
  // typed); if the queue really is gone, saving says so.
  const [lastDefinition, setLastDefinition] = useState<ReviewQueueDefinition | null>(null);
  if (definition && definition !== lastDefinition) setLastDefinition(definition);
  const settingsQueue = definition ?? (lastDefinition?.id === queueId ? lastDefinition : null);
  const summary = health?.summary ?? mySummary;
  const { run: runRowAction } = useWorkItemActions();
  const supervisor = useSupervisorActions({ queues: definitions, onChanged: load });
  // Move targets, computed the way the row menu computes them.
  const otherQueues = useMemo(() => definitions.filter((d) => d.id !== queueId), [definitions, queueId]);
  const annotatorRows = useMemo(
    () => queueAnnotatorRows(definition?.eligibleAnnotators ?? [], health?.reviewers ?? []),
    [definition?.eligibleAnnotators, health?.reviewers],
  );

  const refreshNow = async () => {
    setRefreshing(true);
    references.reload();
    try {
      await load();
    } finally {
      setRefreshing(false);
    }
  };

  /** After a claim: the item is the caller's now, so reload the queue and Home › Tasks. */
  const afterClaim = async () => {
    await Promise.all([load(), reviewWork?.refresh()]);
  };

  const claim = async (targets: ReviewItem[], busyId: string) => {
    if (targets.length === 0) return;
    setClaiming(busyId);
    reviewWork?.beginMutation();
    let ok = 0;
    const failed: string[] = [];
    for (const item of targets) {
      try {
        await claimItem(item);
        ok += 1;
      } catch (err) {
        failed.push(`${itemName(item)} (${describeApiError(err, messages.claimItemAction, intl)})`);
      }
    }
    if (ok > 0)
      setSuccessMessage(
        targets.length === 1
          ? intl.formatMessage(messages.claimed, { name: itemName(targets[0]) })
          : intl.formatMessage(messages.claimedCount, { count: ok }),
      );
    if (failed.length > 0) setErrorMessage(intl.formatMessage(messages.claimFailed, { count: failed.length, failures: failed.join('; ') }));
    setSelected([]);
    try {
      await afterClaim();
    } finally {
      setClaiming(null);
    }
  };

  const claimNext = async () => {
    setClaiming('next');
    reviewWork?.beginMutation();
    try {
      const result = await claimNextItem(queueId);
      if (result.item) {
        setSuccessMessage(intl.formatMessage(messages.claimed, { name: itemName(result.item) }));
      } else {
        const code = result.reason ?? '';
        setErrorMessage(intl.formatMessage(isClaimNextReason(code) ? claimNextReasons[code] : messages.claimNextNone));
      }
      await afterClaim();
    } catch (err) {
      setErrorMessage(describeApiError(err, messages.claimNextItemAction, intl));
    } finally {
      setClaiming(null);
    }
  };

  /** An Annotator's row menu entry: Claim, for an item waiting for review. */
  const claimMenuItems = (item: WorkItem) => {
    const claimable = !!item.reviewItem && isClaimable(item.reviewItem);
    // The assignee as the table shows it: "You" for the caller's item, else the Annotator's e-mail.
    const { assignee } = workItemView(item, intl);
    return [
      {
        id: 'claim',
        text: intl.formatMessage(messages.claim),
        disabled: !claimable,
        disabledReason: claimable
          ? undefined
          : item.assignedToMe
            ? intl.formatMessage(messages.claimAssignedToYou)
            : assignee
              ? intl.formatMessage(messages.claimAssignedTo, { annotator: assignee })
              : intl.formatMessage(messages.claimNotWaiting),
      },
    ];
  };

  const handleRowAction = (item: WorkItem, action: string) => {
    if (action === 'claim') {
      if (item.reviewItem) void claim([item.reviewItem], item.id);
      return;
    }
    if (isAdmin && isSupervisorAction(action)) {
      if (item.reviewItem) supervisor.open(action, [item.reviewItem]);
      return;
    }
    runRowAction(item, action);
  };

  const selectedItems = selected.flatMap((s) => (s.reviewItem ? [s.reviewItem] : []));
  const assignable = selectedItems.filter(isAssignable);
  const unassignable = selectedItems.filter(isUnassignable);
  const removable = selectedItems.filter(isRemovable);
  const claimable = selectedItems.filter(isClaimable);
  const counted = (label: string, n: number) => (n > 0 ? `${label} (${n})` : label);
  // Skip All Reviews: an Admin any OPEN or CLAIMED item; a Reviewer an OPEN item or their own claim.
  const skippable = selectedItems.filter((i) => isSkippableQueueItem(i, !!isAdmin));
  // The Skip All Reviews group of the table's More actions menu.
  const skipGroup: ButtonDropdownProps.ItemGroup = {
    text: intl.formatMessage(messages.skipGroup),
    items: [
      {
        id: 'skip-selected',
        text: counted(intl.formatMessage(messages.skipAllReviews), skippable.length),
        disabled: skippable.length === 0,
        disabledReason: intl.formatMessage(actionReasonMessages.noSkippableSelection),
      },
      { id: 'skip-by-profile', text: intl.formatMessage(messages.skipByProfile) },
    ],
  };
  // The Admin's queue group: move the selection to another queue, or take it out of the queues.
  const queueGroup: ButtonDropdownProps.ItemGroup = {
    text: intl.formatMessage(messages.queueGroup),
    items: [
      {
        id: 'move',
        text: counted(intl.formatMessage(messages.move), selectedItems.length),
        disabled: selectedItems.length === 0 || otherQueues.length === 0,
        disabledReason: otherQueues.length === 0 ? intl.formatMessage(messages.noOtherQueue) : intl.formatMessage(messages.selectToMove),
      },
      {
        id: 'remove',
        text: counted(intl.formatMessage(messages.removeFromQueue), removable.length),
        disabled: removable.length === 0,
        disabledReason: intl.formatMessage(messages.selectToRemove),
      },
    ],
  };
  const onMoreAction = (id: string) => {
    if (id === 'skip-selected') setBulkSkip({ mode: 'SELECTED', keys: skippable.map((i) => i.objectKey) });
    else if (id === 'skip-by-profile') setBulkSkip({ mode: 'PROFILE', keys: [] });
    else if (id === 'move') supervisor.open('move', selectedItems);
    else if (id === 'remove') supervisor.open('remove', removable);
  };
  const moreActions = (groups: ButtonDropdownProps.ItemGroup[]) => (
    <ButtonDropdown items={groups} onItemClick={({ detail }) => onMoreAction(detail.id)}>
      <FormattedMessage {...messages.moreActions} />
    </ButtonDropdown>
  );
  const afterBulkSkip = async () => {
    reviewWork?.beginMutation();
    setSelected([]);
    await load();
  };

  const loadMore = async () => {
    // A read already running would supersede this one, so the button is off while one
    // runs (`userReading`); this guards a click that lands before that renders.
    if (!nextToken || userReads.current > 0) return;
    setLoadingMore(true);
    // Load more takes part in the same guard as the other loads: a poll tick waits for
    // it, and a Refresh started meanwhile (which already reads the added page, as the
    // page is counted before the fetch) wins over it.
    const seq = ++loadSeq.current;
    loadsInFlight.current += 1;
    const shown = pagesShown.current.queue === queueId ? pagesShown.current.pages : 1;
    pagesShown.current = { queue: queueId, pages: shown + 1 };
    try {
      const page = await fetchQueueItems({ queueName: queueId, claimable: false, limit: PAGE, nextToken });
      if (seq !== loadSeq.current) return;
      setItems((prev) => [...(prev ?? []), ...page.items.map(fromReviewItem(isAdmin ? 'review' : 'queues'))]);
      setNextToken(page.nextToken ?? null);
    } catch (err) {
      // A Refresh that superseded this read has already counted the page it showed.
      if (seq !== loadSeq.current) return;
      pagesShown.current = { queue: queueId, pages: shown };
      if (isRefusedPageToken(err)) {
        setTokenRefused(true);
        setNextToken(null);
      } else {
        setErrorMessage(describeApiError(err, messages.loadMoreItemsAction, intl));
      }
    } finally {
      loadsInFlight.current -= 1;
      setLoadingMore(false);
    }
  };

  const restartList = async () => {
    setRestarting(true);
    pagesShown.current = { queue: queueId, pages: 1 };
    try {
      await load();
    } finally {
      setRestarting(false);
    }
  };

  const title = definition?.name || summary?.displayName || queueId;
  useEffect(() => {
    if (title) onName?.(title);
  }, [title, onName]);
  const eligible = definition?.eligibleAnnotators ?? [];
  const description = definition?.description || summary?.description || intl.formatMessage(messages.defaultDescription);

  const openSettings = async () => {
    setSettingsOpen(true);
    if (annotators != null) return;
    try {
      setAnnotators(await listAnnotatorEmails());
    } catch (err) {
      logger.warn('listAnnotators failed', err);
      setAnnotators([]);
    }
  };

  return (
    <ContentLayout
      header={
        <Header
          variant="h1"
          description={description}
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              {isAdmin && (
                <Button iconName="settings" disabled={!definition} onClick={() => void openSettings()}>
                  <FormattedMessage {...messages.settings} />
                </Button>
              )}
              <Button
                iconName="refresh"
                ariaLabel={intl.formatMessage(messages.refresh)}
                loading={refreshing}
                onClick={() => void refreshNow()}
              >
                <FormattedMessage {...messages.refresh} />
              </Button>
            </SpaceBetween>
          }
        >
          {title}
        </Header>
      }
    >
      <SpaceBetween size="l">
        {error != null && (
          <Alert
            type={items ? 'warning' : 'error'}
            header={intl.formatMessage(items ? messages.stale : messages.loadError)}
            action={
              <Button onClick={() => void load()}>
                <FormattedMessage {...messages.retry} />
              </Button>
            }
          >
            {describeApiError(error, messages.loadQueueAction, intl)}
          </Alert>
        )}
        {summary && (
          <QueueProgress
            // A finished item leaves its queue, so progress here is the work underway.
            count={summary.claimed}
            total={summary.unclaimed + summary.claimed}
            countLabel="underway"
            description={intl.formatMessage(messages.progressDescription)}
          />
        )}
        <Container
          header={
            <Header variant="h2">
              <FormattedMessage {...messages.keyMetrics} />
            </Header>
          }
        >
          {!isAdmin ? (
            mySummary ? (
              <KeyValuePairs
                columns={4}
                items={[
                  { label: intl.formatMessage(messages.metricPending), value: mySummary.unclaimed },
                  { label: intl.formatMessage(messages.metricAssigned), value: mySummary.claimed },
                  { label: intl.formatMessage(messages.metricAssignedToYou), value: mySummary.claimedByMe },
                  {
                    label: intl.formatMessage(messages.metricOldestWaiting),
                    value: mySummary.oldestEnqueuedAt ? (
                      <span title={formatDateTime(mySummary.oldestEnqueuedAt, locale)}>
                        {formatRelativeTime(
                          mySummary.oldestEnqueuedAt,
                          locale,
                          undefined,
                          intl.formatMessage(relativeTimeMessages.justNow),
                        )}
                      </span>
                    ) : (
                      '—'
                    ),
                  },
                ]}
              />
            ) : (
              <Box color="text-body-secondary">
                <FormattedMessage {...(items ? messages.notListed : messages.loading)} />
              </Box>
            )
          ) : summary || definition ? (
            <KeyValuePairs
              columns={5}
              items={[
                { label: intl.formatMessage(messages.metricPending), value: summary?.unclaimed ?? '—' },
                {
                  label: intl.formatMessage(messages.metricAssigned),
                  value: summary ? Math.max(0, summary.claimed - (summary.inProgress ?? 0)) : '—',
                },
                { label: intl.formatMessage(messages.metricInProgress), value: summary?.inProgress ?? '—' },
                {
                  label: intl.formatMessage(messages.metricAnnotators),
                  value: definition ? eligible.length : (summary?.annotators ?? '—'),
                },
                { label: intl.formatMessage(messages.metricPriority), value: definition?.priority ?? summary?.priority ?? '—' },
              ]}
            />
          ) : (
            <Box color="text-body-secondary">
              <FormattedMessage {...(items ? messages.notDefined : messages.loading)} />
            </Box>
          )}
        </Container>
        {isAdmin && <QueueAnnotatorsTable rows={annotatorRows} loading={definition == null && health == null && error == null} />}
        {isAdmin && <QueueReferencesContainer state={references} />}
        <WorkItemsTable
          items={items ?? []}
          columns={ITEM_COLUMNS}
          defaultVisible={DEFAULT_VISIBLE_ITEM_COLUMNS}
          preferencesKey={ITEM_PREFERENCES_KEY}
          loading={(items == null && error == null) || (refreshing && (items ?? []).length === 0)}
          title={intl.formatMessage(ITEMS_TITLES[workItemKinds(items ?? [])])}
          onRowAction={handleRowAction}
          extraRowActions={(item) => (isAdmin ? supervisor.menuItems(item.reviewItem) : claimMenuItems(item))}
          busyRowId={claiming}
          showStatusFilter
          selectionType="multi"
          selectedItems={selected}
          onSelectionChange={setSelected}
          actions={
            isAdmin ? (
              <SpaceBetween direction="horizontal" size="xs">
                <span title={assignable.length === 0 ? intl.formatMessage(messages.selectWaiting) : undefined}>
                  <Button disabled={assignable.length === 0} onClick={() => supervisor.open('assign', assignable)}>
                    {counted(intl.formatMessage(messages.assignTo), assignable.length)}
                  </Button>
                </span>
                <span title={unassignable.length === 0 ? intl.formatMessage(messages.selectAssigned) : undefined}>
                  <Button disabled={unassignable.length === 0} onClick={() => supervisor.open('unassign', unassignable)}>
                    {counted(intl.formatMessage(messages.unassign), unassignable.length)}
                  </Button>
                </span>
                {moreActions([queueGroup, skipGroup])}
              </SpaceBetween>
            ) : (
              <SpaceBetween direction="horizontal" size="xs">
                <span title={claimable.length === 0 ? intl.formatMessage(messages.selectWaiting) : undefined}>
                  <Button
                    disabled={claimable.length === 0 || claiming !== null}
                    loading={claiming === 'selected'}
                    onClick={() => void claim(claimable, 'selected')}
                  >
                    {counted(intl.formatMessage(messages.claim), claimable.length)}
                  </Button>
                </span>
                <Button
                  variant="primary"
                  disabled={claiming !== null && claiming !== 'next'}
                  loading={claiming === 'next'}
                  onClick={() => void claimNext()}
                >
                  <FormattedMessage {...messages.nextItem} />
                </Button>
                {canReview && moreActions([skipGroup])}
              </SpaceBetween>
            )
          }
          description={intl.formatMessage(isAdmin ? messages.adminDescription : messages.annotatorDescription)}
          footer={
            nextToken ? (
              <Box textAlign="center">
                <Button loading={loadingMore} disabled={userReading} onClick={() => void loadMore()}>
                  <FormattedMessage {...messages.loadMore} />
                </Button>
              </Box>
            ) : tokenRefused ? (
              // Where Load more was, so the explanation appears where the user clicked.
              <ListRestartAlert onRestart={() => void restartList()} restarting={restarting} />
            ) : undefined
          }
        />
      </SpaceBetween>
      {supervisor.modals}
      <QueueDefinitionModal
        visible={settingsOpen && !!settingsQueue}
        queue={settingsQueue}
        existingIds={[]}
        annotators={annotators ?? []}
        annotatorsLoading={annotators == null}
        onDismiss={() => setSettingsOpen(false)}
        onSaved={(q) => {
          if (q) {
            setSuccessMessage(intl.formatMessage(messages.saved, { name: q.name }));
            // Show the saved definition at once (its name in the title and breadcrumb), and
            // keep it through reads that still return the old one.
            savedDefinitions.remember(q);
            setDefinitions((defs) => savedDefinitions.apply(defs));
          }
          setSettingsOpen(false);
          void load();
        }}
      />
      {bulkSkip && (
        <BulkSkipModal
          mode={bulkSkip.mode}
          objectKeys={bulkSkip.keys}
          onDismiss={() => setBulkSkip(null)}
          onJobStarted={(jobId) => {
            setBulkSkip(null);
            setSuccessMessage(intl.formatMessage(messages.skipJobStarted));
            navigate(jobDetailPath(jobId));
          }}
          onFinished={(result) => {
            setBulkSkip(null);
            setBulkResults(result);
            void afterBulkSkip();
          }}
        />
      )}
      {bulkResults && (
        <BulkResultsModal
          header={intl.formatMessage(messages.skipResultsHeader)}
          counts={bulkResults.counts}
          results={bulkResults.results}
          exportName={`skip-all-reviews-${bulkResults.jobId ?? 'results'}`}
          onDismiss={() => setBulkResults(null)}
        />
      )}
    </ContentLayout>
  );
};

export default ReviewQueuePage;
