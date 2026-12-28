// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * AnnotationWorkspace — a test set's annotation queue page.
 * Route: /review-queues/test-sets/:testSetId
 *
 * Worst-first: documents are ordered by confidence-alert count so each review removes
 * the most expected error. The page shows the team's progress and, for an Admin,
 * assigns documents to the Annotators listed on the queue (an assignment does not
 * expire) and sets how long an assigned document waits before its Annotator is
 * reminded. A listed Annotator (from Home › Queues) claims an unassigned document
 * instead, which assigns it to them. Each row opens the edit screen
 * (TestSetItemEdit), where documents are edited (read-only unless assigned to the
 * viewer).
 *
 * The URL is safe to share: it only navigates, and every operation is authorized
 * server-side against the caller's allowedTestSets.
 */

import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { defineMessages, FormattedMessage, useIntl, type MessageDescriptor, type NoMessageValues } from 'react-intl';
import { useNavigate, useParams, useSearchParams } from 'react-router';
import {
  Alert,
  Box,
  Button,
  ButtonDropdown,
  ColumnLayout,
  Container,
  ContentLayout,
  CopyToClipboard,
  Header,
  Link,
  Modal,
  Pagination,
  Select,
  SpaceBetween,
  Spinner,
  Table,
  TextFilter,
} from '@cloudscape-design/components';
import type { SelectProps } from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../../api/client-shim';
import { estimateReviewEffort, getAnnotationQueue, removeDocumentsFromTestSet } from '../../graphql/generated';
import useAppContext from '../../contexts/app';
import useSettingsContext from '../../contexts/settings';
import { useOptionalReviewWork } from '../../hooks/use-review-work';
import useUserRole from '../../hooks/use-user-role';
import { describeApiError, isAuthorizationError } from '../../hooks/utils/graphql-error';
import { SHOW_REVIEWED, testSetAnnotateHref, testSetItemPath } from '../../routes/constants';
import AssignModal from '../review-queues/AssignModal';
import QueueAnnotatorsTable, { queueAnnotatorRows } from '../review-queues/QueueAnnotatorsTable';
import QueueProgress, { progressPercent } from '../review-queues/QueueProgress';
import { ANNOTATOR_SORTING_COLUMN, sortByAnnotator } from './annotator-sort';
import QueueDefinitionModal from '../review-queues/QueueDefinitionModal';
import type { TestSetQueueTarget } from '../review-queues/QueueDefinitionModal';
import {
  assignTestSetDocuments,
  claimTestSetDocument,
  listAnnotatorEmails,
  listTestSetQueues,
  unassignTestSetDocuments,
} from '../review-queues/reviewer-assignment';
import VersionBadge from '../common/VersionBadge';
import { usePaginationLabels } from '../common/labels';
import type { AnnotationQueue, QueueItem } from '../edit-screen/test-set-item-edit-adapter';
import { renderAlertCount, renderLabelSource } from './TestSetDetail';
import {
  annotationEditMessages,
  annotationQueueLink,
  currentDraft,
  draftBadgeHoverText,
  estimateDecimals as decimalsFor,
  formatPct,
  queueEmptyText,
  staleLinkVersion as staleVersionFor,
  versionBadgeLabel,
} from './annotation-edit-flags';
import { createLatestResponseGuard } from './latestResponseOnly';
import { formatPercent, useFormatters } from '../../i18n/format';

export type { QueueItem } from '../edit-screen/test-set-item-edit-adapter';

const client = generateClient();
const logger = new ConsoleLogger('AnnotationWorkspace');

/** The queue table's status filter. The documents nobody holds yet are listed by default. */
type DocStatusFilter = 'all' | 'assigned' | 'unassigned';

const DEFAULT_STATUS_FILTER: DocStatusFilter = 'unassigned';

type Count = { readonly count: number };
type Name = { readonly name: string };

const messages = defineMessages<{
  statusAll: NoMessageValues;
  statusAssigned: NoMessageValues;
  statusUnassigned: NoMessageValues;
  queueMissing: NoMessageValues;
  queueDenied: NoMessageValues;
  actionLoadQueue: NoMessageValues;
  actionListAnnotators: NoMessageValues;
  actionAssign: NoMessageValues;
  actionUnassign: NoMessageValues;
  actionClaim: NoMessageValues;
  actionLoadSettings: NoMessageValues;
  actionRemove: NoMessageValues;
  assignedDocuments: { readonly count: number; readonly email: string };
  unassignedDocuments: Count;
  claimedOne: Name;
  claimedMany: Count;
  claimFailed: { readonly count: number; readonly keys: string };
  removed: Name;
  settingsSaved: NoMessageValues;
  showReviewed: NoMessageValues;
  loadingReviewed: NoMessageValues;
  editTitle: NoMessageValues;
  notAvailableHeader: NoMessageValues;
  notAvailableBody: NoMessageValues;
  pageDescription: NoMessageValues;
  settings: NoMessageValues;
  copyLink: NoMessageValues;
  linkCopied: NoMessageValues;
  copyFailed: NoMessageValues;
  title: Name;
  bucketMissing: NoMessageValues;
  retry: NoMessageValues;
  staleHeader: { readonly version: number };
  staleBody: { readonly version: number };
  staleBodyWithCopy: { readonly version: number };
  progressDescription: NoMessageValues;
  keyMetrics: NoMessageValues;
  metricStatus: NoMessageValues;
  statusNote: { readonly completed: number; readonly total: number };
  metricPending: NoMessageValues;
  pendingNote: NoMessageValues;
  metricAssigned: NoMessageValues;
  assignedNote: NoMessageValues;
  metricAnnotators: NoMessageValues;
  annotatorsNote: NoMessageValues;
  metricAccuracy: NoMessageValues;
  accuracyAfterReview: { readonly accuracy: string };
  accuracyRefine: NoMessageValues;
  metricEvidence: NoMessageValues;
  evidencePrior: NoMessageValues;
  evidenceMeasured: NoMessageValues;
  evidencePartiallyMeasured: NoMessageValues;
  evidenceUnreliable: NoMessageValues;
  evidenceOther: { readonly confidence: string };
  orderingCovers: { readonly inspected: number; readonly total: number };
  labelingHeader: NoMessageValues;
  labelingProgress: { readonly labeled: number; readonly total: number };
  labelingEmpty: NoMessageValues;
  preparingHeader: NoMessageValues;
  preparingBody: { readonly ready: number; readonly total: number };
  loadingQueue: NoMessageValues;
  tableLoading: NoMessageValues;
  completeHeader: NoMessageValues;
  completeBody: NoMessageValues;
  selectionGroup: NoMessageValues;
  selectAll: NoMessageValues;
  selectItem: Name;
  tableDescriptionAdmin: NoMessageValues;
  tableDescriptionClaim: NoMessageValues;
  tableDescription: NoMessageValues;
  claimDisabled: NoMessageValues;
  claimCount: Count;
  claim: NoMessageValues;
  unassignDisabled: NoMessageValues;
  unassignCount: Count;
  unassign: NoMessageValues;
  assignDisabled: NoMessageValues;
  assignToCount: Count;
  assignTo: NoMessageValues;
  documents: NoMessageValues;
  findDocument: NoMessageValues;
  matches: Count;
  filterByStatus: NoMessageValues;
  colDocument: NoMessageValues;
  colLabels: NoMessageValues;
  colConfidence: NoMessageValues;
  colAnnotator: NoMessageValues;
  colActions: NoMessageValues;
  rowActions: Name;
  view: NoMessageValues;
  edit: NoMessageValues;
  assignedToYou: NoMessageValues;
  assignedTo: { readonly email: string };
  documentComplete: NoMessageValues;
  claiming: NoMessageValues;
  reassign: NoMessageValues;
  assign: NoMessageValues;
  delete: NoMessageValues;
  emptyNoDocuments: NoMessageValues;
  emptyFiltered: NoMessageValues;
  deleteHeader: NoMessageValues;
  cancel: NoMessageValues;
  deleteBody: Name;
}>({
  statusAll: {
    id: 'testStudio.annotationWorkspace.statusAll',
    defaultMessage: 'All documents',
    description: "Option of the status filter of a test set's queue table: list every document, reviewed ones included.",
  },
  statusAssigned: {
    id: 'testStudio.annotationWorkspace.statusAssigned',
    defaultMessage: 'Assigned',
    description: "Option of the status filter of a test set's queue table: list the documents assigned to an Annotator.",
  },
  statusUnassigned: {
    id: 'testStudio.annotationWorkspace.statusUnassigned',
    defaultMessage: 'Not assigned',
    description: "Option of the status filter of a test set's queue table: list the open documents nobody holds yet.",
  },
  queueMissing: {
    id: 'testStudio.annotationWorkspace.queueMissing',
    defaultMessage: 'The annotation queue could not be loaded.',
    description: "Error on a test set's queue page when the server returned no queue.",
  },
  queueDenied: {
    id: 'testStudio.annotationWorkspace.queueDenied',
    defaultMessage: 'You do not have access to this test set. Ask an Admin to give your account access.',
    description: "Error on a test set's queue page when the user's account may not read the test set. Admin is a role name.",
  },
  actionLoadQueue: {
    id: 'testStudio.annotationWorkspace.actionLoadQueue',
    defaultMessage: 'load the annotation queue',
    description:
      "Infinitive verb phrase inserted into an error sentence such as 'Failed to {action}: …' on a test set's queue page, when the queue could not be loaded.",
  },
  actionListAnnotators: {
    id: 'testStudio.annotationWorkspace.actionListAnnotators',
    defaultMessage: 'list the Annotators',
    description:
      "Infinitive verb phrase inserted into an error sentence such as 'Failed to {action}: …' on a test set's queue page, when the Annotators to assign to could not be listed. Annotator is a role name.",
  },
  actionAssign: {
    id: 'testStudio.annotationWorkspace.actionAssign',
    defaultMessage: 'assign the documents',
    description:
      "Infinitive verb phrase inserted into an error sentence such as 'Failed to {action}: …' on a test set's queue page, when assigning documents failed.",
  },
  actionUnassign: {
    id: 'testStudio.annotationWorkspace.actionUnassign',
    defaultMessage: 'unassign the documents',
    description:
      "Infinitive verb phrase inserted into an error sentence such as 'Failed to {action}: …' on a test set's queue page, when unassigning documents failed.",
  },
  actionClaim: {
    id: 'testStudio.annotationWorkspace.actionClaim',
    defaultMessage: 'claim the document',
    description:
      "Infinitive verb phrase inserted into an error sentence such as 'Failed to {action}: …' on a test set's queue page, when claiming one document failed.",
  },
  actionLoadSettings: {
    id: 'testStudio.annotationWorkspace.actionLoadSettings',
    defaultMessage: 'load the queue settings',
    description:
      "Infinitive verb phrase inserted into an error sentence such as 'Failed to {action}: …' on a test set's queue page, when the queue settings could not be loaded.",
  },
  actionRemove: {
    id: 'testStudio.annotationWorkspace.actionRemove',
    defaultMessage: 'remove the document',
    description:
      "Infinitive verb phrase inserted into an error sentence such as 'Failed to {action}: …' on a test set's queue page, when removing a document from the test set failed.",
  },
  assignedDocuments: {
    id: 'testStudio.annotationWorkspace.assignedDocuments',
    defaultMessage: 'Assigned {count, plural, one {# document} other {# documents}} to {email}.',
    description:
      "Success notice on a test set's queue page after an Admin assigned documents. {count} is the number of documents assigned; {email} is the Annotator's email address.",
  },
  unassignedDocuments: {
    id: 'testStudio.annotationWorkspace.unassignedDocuments',
    defaultMessage: 'Unassigned {count, plural, one {# document} other {# documents}}.',
    description:
      "Success notice on a test set's queue page after an Admin unassigned documents. {count} is the number of documents unassigned.",
  },
  claimedOne: {
    id: 'testStudio.annotationWorkspace.claimedOne',
    defaultMessage: 'Claimed {name}. Work it in Home › Tasks.',
    description:
      "Success notice on a test set's queue page after an Annotator claimed one document from its row. {name} is the document's name. 'Home › Tasks' is the path to the Tasks page in the navigation.",
  },
  claimedMany: {
    id: 'testStudio.annotationWorkspace.claimedMany',
    defaultMessage: 'Claimed {count, plural, one {# document} other {# documents}}. Work them in Home › Tasks.',
    description:
      "Success notice on a test set's queue page after an Annotator claimed the selected documents. {count} is the number claimed. 'Home › Tasks' is the path to the Tasks page in the navigation.",
  },
  claimFailed: {
    id: 'testStudio.annotationWorkspace.claimFailed',
    defaultMessage:
      '{count, plural, one {# document was not claimed, usually because another Annotator took it first: {keys}} other {# documents were not claimed, usually because another Annotator took them first: {keys}}}',
    description:
      "Error on a test set's queue page when some of the selected documents could not be claimed. {count} is the number not claimed; {keys} is their names, separated by commas. Annotator is a role name.",
  },
  removed: {
    id: 'testStudio.annotationWorkspace.removed',
    defaultMessage: 'Removed {name} from the test set.',
    description: "Success notice on a test set's queue page after an Admin deleted a document from the set. {name} is the document's name.",
  },
  settingsSaved: {
    id: 'testStudio.annotationWorkspace.settingsSaved',
    defaultMessage: 'Saved the queue settings.',
    description: "Success notice on a test set's queue page after the queue settings dialog was saved.",
  },
  showReviewed: {
    id: 'testStudio.annotationWorkspace.showReviewed',
    defaultMessage: 'Show reviewed documents',
    description: "Button on a test set's queue page that also lists the documents already reviewed.",
  },
  loadingReviewed: {
    id: 'testStudio.annotationWorkspace.loadingReviewed',
    defaultMessage: 'Loading reviewed documents…',
    description: "Progress text beside a spinner on a test set's queue page while the reviewed documents are being loaded.",
  },
  editTitle: {
    id: 'testStudio.annotationWorkspace.editTitle',
    defaultMessage: 'Edit',
    description: "Page title of a test set's queue page shown to a user whose role may not open it.",
  },
  notAvailableHeader: {
    id: 'testStudio.annotationWorkspace.notAvailableHeader',
    defaultMessage: 'Not available for your account',
    description: "Header of the error on a test set's queue page for a user whose role may not open it.",
  },
  notAvailableBody: {
    id: 'testStudio.annotationWorkspace.notAvailableBody',
    defaultMessage: 'Editing ground truth requires an Annotator, Author or Admin role.',
    description:
      "Body of the error on a test set's queue page for a user whose role may not open it. Annotator, Author and Admin are role names.",
  },
  pageDescription: {
    id: 'testStudio.annotationWorkspace.pageDescription',
    defaultMessage: 'Review the documents with the most confidence alerts first — each one corrected removes the most likely errors.',
    description: "Description under the title of a test set's queue page.",
  },
  settings: {
    id: 'testStudio.annotationWorkspace.settings',
    defaultMessage: 'Settings',
    description: "Button on a test set's queue page that opens the queue settings dialog (Admin only).",
  },
  copyLink: {
    id: 'testStudio.annotationWorkspace.copyLink',
    defaultMessage: 'Copy queue link',
    description: "Button on a test set's queue page that copies a link to the queue.",
  },
  linkCopied: {
    id: 'testStudio.annotationWorkspace.linkCopied',
    defaultMessage: 'Queue link copied',
    description: "Confirmation shown briefly after the queue link was copied, on a test set's queue page.",
  },
  copyFailed: {
    id: 'testStudio.annotationWorkspace.copyFailed',
    defaultMessage: 'Could not copy the queue link',
    description: "Error shown briefly when the queue link could not be copied, on a test set's queue page.",
  },
  title: {
    id: 'testStudio.annotationWorkspace.title',
    defaultMessage: 'Test set: {name}',
    description: "Title of a test set's queue page. {name} is the test set's name (or its id until the name has loaded).",
  },
  bucketMissing: {
    id: 'testStudio.annotationWorkspace.bucketMissing',
    defaultMessage: 'TestSetBucket is not configured in settings.',
    description:
      "Error on a test set's queue page when the deployment's settings have no test set bucket. TestSetBucket is a setting name: keep it as is.",
  },
  retry: {
    id: 'testStudio.annotationWorkspace.retry',
    defaultMessage: 'Retry',
    description: "Button of the error on a test set's queue page that loads the queue again.",
  },
  staleHeader: {
    id: 'testStudio.annotationWorkspace.staleHeader',
    defaultMessage: 'This link refers to version {version, number, ::group-off}, which is closed',
    description:
      "Header of the warning on a test set's queue page opened from a link to a version that has since been published. {version} is the version number the link names.",
  },
  staleBody: {
    id: 'testStudio.annotationWorkspace.staleBody',
    defaultMessage:
      'That version has been published. You are now annotating toward version {version, number, ::group-off}; the link in your address bar is out of date.',
    description:
      "Body of the warning on a test set's queue page opened from a link to a published version, for a user who cannot copy the queue link. {version} is the number of the version now open.",
  },
  staleBodyWithCopy: {
    id: 'testStudio.annotationWorkspace.staleBodyWithCopy',
    defaultMessage:
      'That version has been published. You are now annotating toward version {version, number, ::group-off}; the link in your address bar is out of date. Use Copy queue link for the current one.',
    description:
      "Body of the warning on a test set's queue page opened from a link to a published version. {version} is the number of the version now open. 'Copy queue link' names the page's button of that name.",
  },
  progressDescription: {
    id: 'testStudio.annotationWorkspace.progressDescription',
    defaultMessage: 'Shared across everyone annotating this test set',
    description: "Description of the Queue Progress panel on a test set's queue page.",
  },
  keyMetrics: {
    id: 'testStudio.annotationWorkspace.keyMetrics',
    defaultMessage: 'Key Metrics',
    description: "Heading of the panel of figures on a test set's queue page.",
  },
  metricStatus: {
    id: 'testStudio.annotationWorkspace.metricStatus',
    defaultMessage: 'Status',
    description: "Label of the Key Metrics figure on a test set's queue page that shows the percentage of documents completed. Short.",
  },
  statusNote: {
    id: 'testStudio.annotationWorkspace.statusNote',
    defaultMessage: '{completed, plural, one {#} other {#}} of {total, plural, one {# document} other {# documents}} completed',
    description:
      "Note under the Status figure on a test set's queue page. {completed} is the number of documents completed, a plural so that a translation can agree its words with it (the English is the same in both branches); {total} the set's documents.",
  },
  metricPending: {
    id: 'testStudio.annotationWorkspace.metricPending',
    defaultMessage: 'Pending',
    description: "Label of the Key Metrics figure on a test set's queue page that counts the open documents nobody holds. Short.",
  },
  pendingNote: {
    id: 'testStudio.annotationWorkspace.pendingNote',
    defaultMessage: 'not assigned yet',
    description: "Note under the Pending figure on a test set's queue page (the figure is a number of documents).",
  },
  metricAssigned: {
    id: 'testStudio.annotationWorkspace.metricAssigned',
    defaultMessage: 'Assigned',
    description:
      "Label of the Key Metrics figure on a test set's queue page that counts the open documents assigned to an Annotator. Short.",
  },
  assignedNote: {
    id: 'testStudio.annotationWorkspace.assignedNote',
    defaultMessage: 'assigned to an Annotator',
    description:
      "Note under the Assigned figure on a test set's queue page (the figure is a number of documents). Annotator is a role name.",
  },
  metricAnnotators: {
    id: 'testStudio.annotationWorkspace.metricAnnotators',
    defaultMessage: 'Annotators',
    description:
      "Label of the Key Metrics figure on a test set's queue page that counts the Annotators holding documents. Annotator is a role name. Short.",
  },
  annotatorsNote: {
    id: 'testStudio.annotationWorkspace.annotatorsNote',
    defaultMessage: 'Annotators with assigned documents',
    description: "Note under the Annotators figure on a test set's queue page. Annotator is a role name.",
  },
  metricAccuracy: {
    id: 'testStudio.annotationWorkspace.metricAccuracy',
    defaultMessage: 'Estimated label accuracy',
    description:
      "Label of the Key Metrics figure on a test set's queue page that shows the set's estimated label accuracy as a percentage.",
  },
  accuracyAfterReview: {
    id: 'testStudio.annotationWorkspace.accuracyAfterReview',
    defaultMessage: '{accuracy} after the recommended review',
    description:
      "Note under the Estimated label accuracy figure on a test set's queue page. {accuracy} is the accuracy expected after the recommended review, as a formatted percentage.",
  },
  accuracyRefine: {
    id: 'testStudio.annotationWorkspace.accuracyRefine',
    defaultMessage: 'reviewing more will refine this',
    description:
      "Note under the Estimated label accuracy figure on a test set's queue page when the recommended review would not raise it.",
  },
  metricEvidence: {
    id: 'testStudio.annotationWorkspace.metricEvidence',
    defaultMessage: 'Evidence',
    description:
      "Label of the Key Metrics figure on a test set's queue page that counts the measurements the accuracy estimate rests on. Short.",
  },
  evidencePrior: {
    id: 'testStudio.annotationWorkspace.evidencePrior',
    defaultMessage: 'measurements — estimate still based on other sets',
    description:
      "Note under the Evidence figure (a number of measurements) on a test set's queue page while the estimate comes from other test sets.",
  },
  evidenceMeasured: {
    id: 'testStudio.annotationWorkspace.evidenceMeasured',
    defaultMessage: 'measurements — measured on this set',
    description:
      "Note under the Evidence figure (a number of measurements) on a test set's queue page when the estimate is measured on this set.",
  },
  evidencePartiallyMeasured: {
    id: 'testStudio.annotationWorkspace.evidencePartiallyMeasured',
    defaultMessage: 'measurements — partially measured on this set',
    description:
      "Note under the Evidence figure (a number of measurements) on a test set's queue page when the estimate is partly measured on this set.",
  },
  evidenceUnreliable: {
    id: 'testStudio.annotationWorkspace.evidenceUnreliable',
    defaultMessage: 'measurements — unreliable on this set',
    description:
      "Note under the Evidence figure (a number of measurements) on a test set's queue page when confidence is not reliable on this set.",
  },
  evidenceOther: {
    id: 'testStudio.annotationWorkspace.evidenceOther',
    defaultMessage: 'measurements — {confidence} on this set',
    description:
      "Note under the Evidence figure (a number of measurements) on a test set's queue page for an estimate confidence this version does not know. {confidence} is the server's value, shown as it is.",
  },
  orderingCovers: {
    id: 'testStudio.annotationWorkspace.orderingCovers',
    defaultMessage:
      'Ordering covers {inspected, plural, one {the # document} other {the # documents}} examined so far, not all {total, number}.',
    description:
      "Note under Key Metrics on a test set's queue page when the worst-first order rests on part of the set. {inspected} is the number of documents examined; {total} the set's documents.",
  },
  labelingHeader: {
    id: 'testStudio.annotationWorkspace.labelingHeader',
    defaultMessage: 'Draft labeling in progress',
    description: "Header of the notice on a test set's queue page while draft labels are being generated.",
  },
  labelingProgress: {
    id: 'testStudio.annotationWorkspace.labelingProgress',
    defaultMessage:
      '{labeled, number} of {total, plural, one {# document} other {# documents}} labeled. Documents appear in the queue as they finish — this page refreshes itself, no need to reload.',
    description:
      "Body of the notice on a test set's queue page while draft labels are being generated. {labeled} is the number of documents labeled so far; {total} the number to label.",
  },
  labelingEmpty: {
    id: 'testStudio.annotationWorkspace.labelingEmpty',
    defaultMessage: 'Nothing to annotate yet. The first documents usually take a couple of minutes.',
    description: "Note in the draft labeling notice on a test set's queue page while no document is ready yet.",
  },
  preparingHeader: {
    id: 'testStudio.annotationWorkspace.preparingHeader',
    defaultMessage: 'Preparing this queue',
    description: "Header of the notice on a test set's queue page while the document summaries are being built.",
  },
  preparingBody: {
    id: 'testStudio.annotationWorkspace.preparingBody',
    defaultMessage:
      "Reading the labels of this test set's documents ({ready, plural, one {#} other {#}} of {total, number} ready). This happens once, in the background; this page refreshes itself.",
    description:
      "Body of the notice on a test set's queue page while the document summaries are being built. {ready} is the number of documents ready, a plural so that a translation can agree its words with it (the English is the same in both branches); {total} the set's documents.",
  },
  loadingQueue: {
    id: 'testStudio.annotationWorkspace.loadingQueue',
    defaultMessage: 'Loading the queue…',
    description: "Progress text beside a spinner on a test set's queue page before the queue has loaded.",
  },
  tableLoading: {
    id: 'testStudio.annotationWorkspace.tableLoading',
    defaultMessage: 'Loading the queue',
    description: "Loading text of the queue table on a test set's queue page while it reloads.",
  },
  completeHeader: {
    id: 'testStudio.annotationWorkspace.completeHeader',
    defaultMessage: 'Queue complete',
    description: "Header of the notice on a test set's queue page when no document is left to review.",
  },
  completeBody: {
    id: 'testStudio.annotationWorkspace.completeBody',
    defaultMessage: 'Every document in this test set has been reviewed. Open a reviewed document to check or change its labels.',
    description: "Body of the notice on a test set's queue page when no document is left to review.",
  },
  selectionGroup: {
    id: 'testStudio.annotationWorkspace.selectionGroup',
    defaultMessage: 'Document selection',
    description: "Screen-reader label of the selection column of a test set's queue table.",
  },
  selectAll: {
    id: 'testStudio.annotationWorkspace.selectAll',
    defaultMessage: 'Select all documents on this page',
    description: "Screen-reader label of the select-all checkbox of a test set's queue table.",
  },
  selectItem: {
    id: 'testStudio.annotationWorkspace.selectItem',
    defaultMessage: 'Select {name}',
    description: "Screen-reader label of a row's checkbox in a test set's queue table. {name} is the document's name.",
  },
  tableDescriptionAdmin: {
    id: 'testStudio.annotationWorkspace.tableDescriptionAdmin',
    defaultMessage:
      'Worst-first: the documents with the most confidence alerts come first. Select documents to assign them to an Annotator.',
    description: "Description of a test set's queue table, for an Admin. Annotator is a role name.",
  },
  tableDescriptionClaim: {
    id: 'testStudio.annotationWorkspace.tableDescriptionClaim',
    defaultMessage:
      'Worst-first: the documents with the most confidence alerts come first. Select documents nobody holds and Claim them to work them in Home › Tasks.',
    description:
      "Description of a test set's queue table, for an Annotator who claims documents. 'Claim' names the table's button of that name; 'Home › Tasks' is the path to the Tasks page in the navigation.",
  },
  tableDescription: {
    id: 'testStudio.annotationWorkspace.tableDescription',
    defaultMessage: 'Worst-first: the documents with the most confidence alerts come first.',
    description: "Description of a test set's queue table, for a user who neither assigns nor claims documents.",
  },
  claimDisabled: {
    id: 'testStudio.annotationWorkspace.claimDisabled',
    defaultMessage: 'Select documents nobody holds yet',
    description: "Why the Claim button of a test set's queue table is disabled: no claimable document is selected.",
  },
  claimCount: {
    id: 'testStudio.annotationWorkspace.claimCount',
    defaultMessage: 'Claim ({count, number})',
    description:
      "Button of a test set's queue table that claims the selected documents. {count} is the number of claimable documents selected. Short.",
  },
  claim: {
    id: 'testStudio.annotationWorkspace.claim',
    defaultMessage: 'Claim',
    description: "Button of a test set's queue table, and a row action, that assigns documents to the current Annotator. Short.",
  },
  unassignDisabled: {
    id: 'testStudio.annotationWorkspace.unassignDisabled',
    defaultMessage: 'Select assigned documents',
    description: "Why the Unassign button of a test set's queue table is disabled: no assigned document is selected.",
  },
  unassignCount: {
    id: 'testStudio.annotationWorkspace.unassignCount',
    defaultMessage: 'Unassign ({count, number})',
    description:
      "Button of a test set's queue table that unassigns the selected documents. {count} is the number of assigned documents selected. Short.",
  },
  unassign: {
    id: 'testStudio.annotationWorkspace.unassign',
    defaultMessage: 'Unassign',
    description: "Button of a test set's queue table that unassigns the selected documents, while none is selected. Short.",
  },
  assignDisabled: {
    id: 'testStudio.annotationWorkspace.assignDisabled',
    defaultMessage: 'Select documents that still need review',
    description: "Why the Assign to… button of a test set's queue table is disabled: no document is selected.",
  },
  assignToCount: {
    id: 'testStudio.annotationWorkspace.assignToCount',
    defaultMessage: 'Assign to… ({count, number})',
    description:
      "Button of a test set's queue table that opens the dialog assigning the selected documents. {count} is the number selected. Short.",
  },
  assignTo: {
    id: 'testStudio.annotationWorkspace.assignTo',
    defaultMessage: 'Assign to…',
    description:
      "Button of a test set's queue table that opens the dialog assigning the selected documents, while none is selected. Short.",
  },
  documents: {
    id: 'testStudio.annotationWorkspace.documents',
    defaultMessage: 'Documents',
    description: "Heading of a test set's queue table.",
  },
  findDocument: {
    id: 'testStudio.annotationWorkspace.findDocument',
    defaultMessage: 'Find a document',
    description: "Placeholder and screen-reader label of the search box of a test set's queue table.",
  },
  matches: {
    id: 'testStudio.annotationWorkspace.matches',
    defaultMessage: '{count, plural, one {# match} other {# matches}}',
    description: "Count beside the search box of a test set's queue table. {count} is the number of documents the search matches. Short.",
  },
  filterByStatus: {
    id: 'testStudio.annotationWorkspace.filterByStatus',
    defaultMessage: 'Filter by status',
    description: "Screen-reader label of the status filter of a test set's queue table.",
  },
  colDocument: {
    id: 'testStudio.annotationWorkspace.colDocument',
    defaultMessage: 'Document',
    description: "Column header of a test set's queue table: the document's name. Short.",
  },
  colLabels: {
    id: 'testStudio.annotationWorkspace.colLabels',
    defaultMessage: 'Labels',
    description: "Column header of a test set's queue table: where the document's labels come from. Short.",
  },
  colConfidence: {
    id: 'testStudio.annotationWorkspace.colConfidence',
    defaultMessage: 'Confidence',
    description: "Column header of a test set's queue table: the document's confidence alerts. Short.",
  },
  colAnnotator: {
    id: 'testStudio.annotationWorkspace.colAnnotator',
    defaultMessage: 'Annotator',
    description: "Column header of a test set's queue table: who the document is assigned to. Annotator is a role name. Short.",
  },
  colActions: {
    id: 'testStudio.annotationWorkspace.colActions',
    defaultMessage: 'Actions',
    description: "Header of the actions column of a test set's queue table, read by screen readers only.",
  },
  rowActions: {
    id: 'testStudio.annotationWorkspace.rowActions',
    defaultMessage: 'Actions for {name}',
    description: "Screen-reader label of a row's actions menu in a test set's queue table. {name} is the document's name.",
  },
  view: {
    id: 'testStudio.annotationWorkspace.view',
    defaultMessage: 'View',
    description: "Row action in a test set's queue table that opens the document to look at it. Short.",
  },
  edit: {
    id: 'testStudio.annotationWorkspace.edit',
    defaultMessage: 'Edit',
    description: "Row action in a test set's queue table that opens the document's edit page. Short.",
  },
  assignedToYou: {
    id: 'testStudio.annotationWorkspace.assignedToYou',
    defaultMessage: 'This document is assigned to you',
    description: "Why a row's Claim action is disabled in a test set's queue table: the document is already the user's.",
  },
  assignedTo: {
    id: 'testStudio.annotationWorkspace.assignedTo',
    defaultMessage: 'Assigned to {email}',
    description:
      "Why a row's Claim action is disabled in a test set's queue table: someone holds the document. {email} is that Annotator's email address.",
  },
  documentComplete: {
    id: 'testStudio.annotationWorkspace.documentComplete',
    defaultMessage: 'This document is complete',
    description: "Why a row's Claim action is disabled in a test set's queue table: the document's review is complete.",
  },
  claiming: {
    id: 'testStudio.annotationWorkspace.claiming',
    defaultMessage: 'Claiming…',
    description: "Why a row's Claim action is disabled in a test set's queue table: another claim is in progress.",
  },
  reassign: {
    id: 'testStudio.annotationWorkspace.reassign',
    defaultMessage: 'Reassign',
    description: "Row action in a test set's queue table that assigns an assigned document to another Annotator. Short.",
  },
  assign: {
    id: 'testStudio.annotationWorkspace.assign',
    defaultMessage: 'Assign',
    description: "Row action in a test set's queue table that assigns the document to an Annotator. Short.",
  },
  delete: {
    id: 'testStudio.annotationWorkspace.delete',
    defaultMessage: 'Delete',
    description:
      "Row action in a test set's queue table, and the confirm button of its dialog, that removes the document from the set. Short.",
  },
  emptyNoDocuments: {
    id: 'testStudio.annotationWorkspace.emptyNoDocuments',
    defaultMessage: 'This test set has no documents yet.',
    description: "Empty state of a test set's queue table when the set has no document.",
  },
  emptyFiltered: {
    id: 'testStudio.annotationWorkspace.emptyFiltered',
    defaultMessage: 'No documents match this filter. Choose All documents to see the rest of the set.',
    description:
      "Empty state of a test set's queue table when the status filter hides every document. 'All documents' names the filter's option of that name.",
  },
  deleteHeader: {
    id: 'testStudio.annotationWorkspace.deleteHeader',
    defaultMessage: 'Delete document',
    description: "Header of the dialog on a test set's queue page that confirms removing a document from the set.",
  },
  cancel: {
    id: 'testStudio.annotationWorkspace.cancel',
    defaultMessage: 'Cancel',
    description: "Button that closes the delete dialog of a test set's queue page without deleting.",
  },
  deleteBody: {
    id: 'testStudio.annotationWorkspace.deleteBody',
    defaultMessage: 'Remove {name} and its labels from this test set? Published versions are not changed.',
    description: "Body of the dialog on a test set's queue page that confirms removing a document. {name} is the document's name.",
  },
});

/** The status filter's options, labelled at render. */
const STATUS_FILTER_OPTIONS: { value: DocStatusFilter; label: MessageDescriptor }[] = [
  { value: 'all', label: messages.statusAll },
  { value: 'assigned', label: messages.statusAssigned },
  { value: 'unassigned', label: messages.statusUnassigned },
];

/** What a foreground queue load reports, worded at render so it follows the UI's language. */
type QueueLoadError = { kind: 'missing' } | { kind: 'denied' } | { kind: 'failed'; cause: unknown };

/** The queue progress panel's count: completed documents. A key of `QueueProgress`, not text. */
const PROGRESS_COUNT: React.ComponentProps<typeof QueueProgress>['countLabel'] = 'completed';

/** Query strings of the links this page builds: technical, not text. */
const FIELD_QUERY = '?field=';
const VIEW_SOURCE_QUERY = '?view=source&from=';
const FROM_QUERY = '?from=';

/** The document's task is complete: reviewed, or skipped under the earlier behaviour. */
const isDone = (d: QueueItem): boolean => d.reviewed || !!d.skipped;

/**
 * Whether a queue document matches a status filter. "Not assigned" is exactly the
 * documents an Annotator can claim: nobody holds them and their task isn't complete.
 */
const matchesStatus = (d: QueueItem, filter: DocStatusFilter): boolean => {
  switch (filter) {
    case 'unassigned':
      return !isDone(d) && !d.assignedTo;
    case 'assigned':
      return !!d.assignedTo;
    default:
      return true;
  }
};

const QUEUE_PAGE_SIZE = 100;
const LABEL_JOB_POLL_MS = 5000;
/** Rows per page in the queue table. */
const QUEUE_ROWS_PER_PAGE = 20;

/** What the review is buying: the set's estimated label accuracy, from estimateReviewEffort. */
interface ReviewImpact {
  baselineError: number;
  residualError: number;
  estimateConfidence: string;
  qualityTier?: string | null;
  qualityTierReason?: string | null;
  totalObservations: number;
}

interface AnnotationQueuePageProps {
  /** Told the test set's name once its queue has loaded (for the breadcrumbs). */
  onName?: (name: string) => void;
}

const AnnotationQueuePage = ({ onName }: AnnotationQueuePageProps): React.JSX.Element => {
  const { testSetId = '' } = useParams<{ testSetId: string }>();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  // A link from before documents had their own page: ?doc=x.pdf[&field=...].
  const legacyDoc = searchParams.get('doc');
  const legacyField = searchParams.get('field');
  // Which version transition a shared queue link belongs to (Copy queue link adds ?v=).
  const requestedVersion = searchParams.get('v');
  const { settings } = useSettingsContext();
  const { setErrorMessage, setSuccessMessage } = useAppContext();
  const { canAnnotate, isAdmin, isAnnotatorOnly, canWorkTestSetQueues, loading: roleLoading } = useUserRole();
  const intl = useIntl();
  const { formatNumber, locale } = useFormatters();
  const paginationLabels = usePaginationLabels();
  // An item opened from here keeps this page in its breadcrumbs: under Review Management for an Admin, Queues otherwise.
  const itemOrigin = isAdmin ? 'review' : 'queues';
  const reviewWork = useOptionalReviewWork();
  // The Annotators listed on this set's queue (Admin): read with the page, and replaced by
  // a saved settings dialog at once rather than waiting for the next read.
  const [eligibleAnnotators, setEligibleAnnotators] = useState<string[] | null>(null);
  useEffect(() => {
    if (!isAdmin || !testSetId) return;
    listTestSetQueues()
      .then((sets) => setEligibleAnnotators(sets.find((s) => s.id === testSetId)?.eligibleAnnotators ?? []))
      .catch((err: unknown) => {
        logger.warn('listTestSetQueues failed', err);
        setEligibleAnnotators([]);
      });
  }, [isAdmin, testSetId]);
  // A non-Admin Annotator claims documents rather than assigning them.
  const claimsWork = canWorkTestSetQueues && !isAdmin;
  const testSetBucket = (settings as Record<string, unknown>).TestSetBucket as string | undefined;

  const [queue, setQueue] = useState<AnnotationQueue | null>(null);
  // The breadcrumb names the set, as the title does, once the queue has loaded.
  const queueName = queue?.name;
  useEffect(() => {
    if (queueName) onName?.(queueName);
  }, [queueName, onName]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<QueueLoadError | null>(null);
  const [queueFilter, setQueueFilter] = useState('');
  const [queuePage, setQueuePage] = useState(1);
  // Worst-first until someone sorts by Annotator; then by assignee, either way.
  const [annotatorSort, setAnnotatorSort] = useState<{ descending: boolean } | null>(null);
  // `?show=reviewed` (a fully labelled set's "Review the set's documents") opens with
  // every document listed, reviewed ones included.
  const [statusFilter, setStatusFilter] = useState<DocStatusFilter>(
    searchParams.get('show') === SHOW_REVIEWED ? 'all' : DEFAULT_STATUS_FILTER,
  );
  const showReviewed = statusFilter === 'all';
  const [selectedRows, setSelectedRows] = useState<QueueItem[]>([]);
  const [assignOpen, setAssignOpen] = useState(false);
  const [candidates, setCandidates] = useState<string[]>([]);
  const [candidatesLoading, setCandidatesLoading] = useState(false);
  const [bulkBusy, setBulkBusy] = useState<'assign' | 'unassign' | 'claim' | null>(null);
  const [claimingKey, setClaimingKey] = useState<string | null>(null);
  const [settingsTarget, setSettingsTarget] = useState<TestSetQueueTarget | null>(null);
  const [deleting, setDeleting] = useState<QueueItem | null>(null);
  const [deleteBusy, setDeleteBusy] = useState(false);
  const [pollTick, setPollTick] = useState(0);
  // Whether the queue in hand was read with reviewed documents included. The server
  // omits them unless asked, so revealing them costs a reload this tracks.
  const [queueIncludesReviewed, setQueueIncludesReviewed] = useState(false);
  /**
   * The set's estimated label accuracy. Review never rewrites a field's confidence;
   * what it improves is the estimate, so this is what a reviewer's work is buying.
   */
  const [impact, setImpact] = useState<ReviewImpact | null>(null);

  /**
   * One guard per mounted page: `useRef(createLatestResponseGuard())` would build a
   * fresh guard on every render and discard all but the first.
   */
  const responseGuard = useMemo(createLatestResponseGuard, []);
  /** The estimate's own guard, so it and the queue reload never cancel each other. */
  const impactGuard = useMemo(createLatestResponseGuard, []);

  /**
   * How many foreground loads are in flight. A count rather than a flag because the
   * spinner belongs to all of them collectively; see `loadQueue`'s `finally`.
   */
  const foregroundLoads = useRef(0);

  /**
   * `background` reconciles without blocking: the spinner (the table's loading state)
   * and the page banner are left alone. Used by the poll while draft labeling runs or
   * summaries build, which nobody asked for and which would otherwise blank the table
   * every few seconds.
   *
   * ⚠️ Reloads overlap — the poll, a status-filter change and the reload after an
   * assignment can all be in flight at once, and each reply's duration scales with the
   * sections it hydrates — so a reply has to prove it is still the newest before it may
   * replace the queue. Otherwise an older reply (say, one read without reviewed
   * documents) lands last and overwrites the one asked for; see `latestResponseOnly.ts`.
   *
   * A background failure is deliberately not raised as the page banner: nothing the
   * user did caused it, and the banner suppresses the "Queue complete" alert, which is
   * gated on there being no error. The next foreground load still reports.
   */
  const loadQueue = useCallback(
    async (background = false) => {
      if (!testSetId) return;
      // Claimed before the await, so precedence is decided by which request started
      // last rather than by which happened to finish last.
      const isCurrentLoad = responseGuard.claim();
      if (!background) {
        foregroundLoads.current += 1;
        setIsLoading(true);
        setError(null);
      }
      try {
        const r = await client.graphql({
          query: getAnnotationQueue,
          variables: { testSetId, limit: QUEUE_PAGE_SIZE, includeCompleted: showReviewed },
        });
        if (!isCurrentLoad()) return;
        const data = r.data?.getAnnotationQueue ?? null;
        if (!data) {
          if (!background) setError({ kind: 'missing' });
          return;
        }
        setQueue(data);
        setQueueIncludesReviewed(showReviewed);
      } catch (err) {
        logger.error('Error loading annotation queue:', err);
        // A superseded request's failure must not put a banner over the request whose
        // rows are actually being shown, for the same reason its success must not
        // replace them.
        if (!background && isCurrentLoad()) {
          setError(isAuthorizationError(err) ? { kind: 'denied' } : { kind: 'failed', cause: err });
        }
      } finally {
        // Cleared when the LAST foreground load finishes, not when this one does.
        //
        // ⚠️ Not `isCurrentLoad()`, which deadlocks: a background load claims the same
        // guard, so it can supersede a foreground one that then declines to clear the
        // spinner no background load will ever clear either — leaving isLoading true
        // for good. Counting in-flight foreground loads keeps the protective half (a
        // superseded reply cannot report "loaded" while the reply that will be shown is
        // still coming) without a state nothing can leave.
        if (!background) {
          foregroundLoads.current = Math.max(0, foregroundLoads.current - 1);
          if (foregroundLoads.current === 0) setIsLoading(false);
        }
      }
    },
    [testSetId, showReviewed, responseGuard],
  );

  const loadImpact = useCallback(async () => {
    if (!testSetId) return;
    const isCurrentEstimate = impactGuard.claim();
    try {
      const response = await client.graphql({ query: estimateReviewEffort, variables: { testSetId } });
      const est = response.data?.estimateReviewEffort;
      if (!est || !isCurrentEstimate()) return;
      setImpact({
        baselineError: est.baselineError ?? 0,
        residualError: est.residualError ?? 0,
        estimateConfidence: est.estimateConfidence ?? 'prior',
        qualityTier: est.qualityTier,
        qualityTierReason: est.qualityTierReason,
        totalObservations: est.calibration?.totalObservations ?? 0,
      });
    } catch (err) {
      // Best-effort: the queue is fully usable without the estimate.
      logger.debug('Could not load review impact:', err);
    }
  }, [testSetId, impactGuard]);

  useEffect(() => {
    void loadImpact();
  }, [loadImpact]);

  useEffect(() => {
    if (legacyDoc) {
      const field = legacyField ? `${FIELD_QUERY}${encodeURIComponent(legacyField)}` : '';
      navigate(`${testSetItemPath(testSetId, legacyDoc)}${field}`, { replace: true });
    }
  }, [legacyDoc, legacyField, testSetId, navigate]);

  useEffect(() => {
    void loadQueue();
  }, [loadQueue]);

  const labelJobRunning = queue?.labelJobStatus === 'RUNNING';
  // The set's document summaries are being built in the background (first open, or
  // after its labels changed as a whole); the page polls until they are ready.
  const summariesBuilding = queue?.summaryStatus === 'BUILDING';

  /**
   * Poll while draft labeling runs: labels are harvested on read, so polling is what
   * advances the job. Keyed on an explicit tick, not the labeled count, which can stay
   * the same for minutes.
   */
  useEffect(() => {
    if (!labelJobRunning && !summariesBuilding) return undefined;
    const timer = setTimeout(async () => {
      await loadQueue(true);
      setPollTick((n) => n + 1);
    }, LABEL_JOB_POLL_MS);
    return () => clearTimeout(timer);
  }, [labelJobRunning, summariesBuilding, pollTick, loadQueue]);

  // Drop selected rows that are no longer listed after a reload.
  useEffect(() => {
    setSelectedRows((prev) => prev.filter((r) => queue?.documents.some((d) => d.objectKey === r.objectKey)));
  }, [queue]);

  const filteredQueue = useMemo(() => {
    const all = (queue?.documents ?? []).filter((d) => matchesStatus(d, statusFilter));
    if (!queueFilter.trim()) return all;
    const needle = queueFilter.trim().toLowerCase();
    return all.filter((d) => d.objectKey.toLowerCase().includes(needle));
  }, [queue, queueFilter, statusFilter]);

  const sortedQueue = useMemo(
    () => (annotatorSort ? sortByAnnotator(filteredQueue, annotatorSort.descending, locale) : filteredQueue),
    [filteredQueue, annotatorSort, locale],
  );
  const queuePageCount = Math.max(1, Math.ceil(sortedQueue.length / QUEUE_ROWS_PER_PAGE));
  const pagedQueue = useMemo(() => {
    const start = (queuePage - 1) * QUEUE_ROWS_PER_PAGE;
    return sortedQueue.slice(start, start + QUEUE_ROWS_PER_PAGE);
  }, [sortedQueue, queuePage]);

  // Every document can be assigned: one with a review record saves through the review
  // API, one without (authored ground truth) through saveTestSetDocumentSection.
  const assignable = selectedRows;
  const unassignable = selectedRows.filter((d) => !!d.assignedTo);
  const sharedAssignee =
    assignable.length > 0 && assignable.every((d) => d.assignedTo === assignable[0].assignedTo) ? assignable[0].assignedTo : null;

  const openAssign = async () => {
    setAssignOpen(true);
    setCandidatesLoading(true);
    try {
      const [annotatorEmails, sets] = await Promise.all([listAnnotatorEmails(), listTestSetQueues()]);
      // Only the Annotators listed on this queue (none listed: no Annotator, Admins only).
      const eligible = new Set((sets.find((t) => t.id === testSetId)?.eligibleAnnotators ?? []).map((e) => e.toLowerCase()));
      setCandidates(annotatorEmails.filter((e) => eligible.has(e.toLowerCase())));
    } catch (err) {
      setErrorMessage(describeApiError(err, messages.actionListAnnotators, intl));
    } finally {
      setCandidatesLoading(false);
    }
  };

  const handleAssign = async (email: string) => {
    setBulkBusy('assign');
    try {
      const done = await assignTestSetDocuments(
        testSetId,
        assignable.map((d) => d.objectKey),
        email,
      );
      setSuccessMessage(intl.formatMessage(messages.assignedDocuments, { count: done.length, email }));
      setAssignOpen(false);
      setSelectedRows([]);
      await loadQueue();
    } catch (err) {
      setErrorMessage(describeApiError(err, messages.actionAssign, intl));
    } finally {
      setBulkBusy(null);
    }
  };

  const handleUnassign = async () => {
    setBulkBusy('unassign');
    try {
      const done = await unassignTestSetDocuments(
        testSetId,
        unassignable.map((d) => d.objectKey),
      );
      setSuccessMessage(intl.formatMessage(messages.unassignedDocuments, { count: done.length }));
      setSelectedRows([]);
      await loadQueue();
    } catch (err) {
      setErrorMessage(describeApiError(err, messages.actionUnassign, intl));
    } finally {
      setBulkBusy(null);
    }
  };

  /** Claim one document: it is assigned to the caller and shows in Home › Tasks. */
  const handleClaim = async (item: QueueItem) => {
    setClaimingKey(item.objectKey);
    reviewWork?.beginMutation();
    try {
      await claimTestSetDocument(testSetId, item.objectKey);
      setSuccessMessage(intl.formatMessage(messages.claimedOne, { name: item.objectKey }));
    } catch (err) {
      setErrorMessage(describeApiError(err, messages.actionClaim, intl));
    } finally {
      setClaimingKey(null);
    }
    await Promise.all([loadQueue(), reviewWork?.refresh()]);
  };

  /** Whether a document can be claimed: nobody holds it and its task isn't complete. */
  const isClaimable = (item: QueueItem): boolean => !item.assignedTo && !isDone(item);
  const claimable = selectedRows.filter(isClaimable);

  /**
   * Claim every selected document. One request per document, in order, so a document
   * another Annotator took in the meantime fails on its own and the rest are still
   * claimed; the server refuses any that are already held (only_if_unassigned).
   */
  const handleBulkClaim = async () => {
    const keys = claimable.map((d) => d.objectKey);
    if (keys.length === 0) return;
    setBulkBusy('claim');
    reviewWork?.beginMutation();
    const failed: string[] = [];
    try {
      for (const key of keys) {
        try {
          await claimTestSetDocument(testSetId, key);
        } catch (err) {
          logger.warn(`claim ${key} failed`, err);
          failed.push(key);
        }
      }
      const claimed = keys.length - failed.length;
      if (claimed > 0) {
        setSuccessMessage(intl.formatMessage(messages.claimedMany, { count: claimed }));
      }
      if (failed.length > 0) {
        setErrorMessage(intl.formatMessage(messages.claimFailed, { count: failed.length, keys: failed.join(', ') }));
      }
      setSelectedRows([]);
    } finally {
      setBulkBusy(null);
    }
    await Promise.all([loadQueue(), reviewWork?.refresh()]);
  };

  /** The set's queue settings, read fresh so the dialog never edits stale values. */
  const openSettings = async () => {
    try {
      const [sets, annotatorEmails] = await Promise.all([listTestSetQueues(), listAnnotatorEmails()]);
      const ref = sets.find((t) => t.id === testSetId);
      setCandidates(annotatorEmails);
      setSettingsTarget({
        testSetId,
        name: ref?.name || testSetId,
        description: ref?.description,
        priority: ref?.priority,
        claimLeaseMinutes: ref?.claimLeaseMinutes,
        eligibleAnnotators: ref?.eligibleAnnotators,
        checklist: ref?.checklist,
        releaseReasons: ref?.releaseReasons,
      });
    } catch (err) {
      setErrorMessage(describeApiError(err, messages.actionLoadSettings, intl));
    }
  };

  // Completed: reviewed, or skipped without a review.
  const completedDocs = queue ? (queue.completedDocs ?? queue.reviewedDocs) : 0;
  const progressPct = queue ? progressPercent(completedDocs, queue.totalDocs) : 0;
  const draft = currentDraft(queue, null);
  const queueLink = annotationQueueLink(window.location.origin, testSetAnnotateHref(testSetId), draft);
  // A link from a transition that has since been published: still usable, but out of date.
  const staleLinkVersion = staleVersionFor(requestedVersion, draft);
  // Whole percent until the curve is measured on this set (see estimateDecimals).
  const estimateDecimals = decimalsFor(impact?.estimateConfidence);

  const onRowAction = (item: QueueItem, action: string) => {
    if (action === 'view') navigate(`${testSetItemPath(testSetId, item.objectKey)}${VIEW_SOURCE_QUERY}${itemOrigin}`);
    else if (action === 'annotate') navigate(`${testSetItemPath(testSetId, item.objectKey)}${FROM_QUERY}${itemOrigin}`);
    else if (action === 'claim') void handleClaim(item);
    else if (action === 'assign') {
      setSelectedRows([item]);
      void openAssign();
    } else if (action === 'delete') setDeleting(item);
  };

  const confirmDelete = async () => {
    if (!deleting) return;
    setDeleteBusy(true);
    try {
      await client.graphql({ query: removeDocumentsFromTestSet, variables: { testSetId, fileNames: [deleting.objectKey] } });
      setSuccessMessage(intl.formatMessage(messages.removed, { name: deleting.objectKey }));
      setSelectedRows((prev) => prev.filter((d) => d.objectKey !== deleting.objectKey));
      setDeleting(null);
      await loadQueue();
    } catch (err) {
      setErrorMessage(describeApiError(err, messages.actionRemove, intl));
    } finally {
      setDeleteBusy(false);
    }
  };

  const metric = (label: string, value: React.ReactNode, note?: string) => (
    <div key={label}>
      <Box variant="awsui-key-label">{label}</Box>
      <Box fontSize="heading-l" fontWeight="bold">
        {value}
      </Box>
      {note && (
        <Box fontSize="body-s" color="text-body-secondary">
          {note}
        </Box>
      )}
    </div>
  );

  const revealReviewed = () => {
    setStatusFilter('all');
    setQueuePage(1);
  };

  /**
   * The reveal for reviewed documents, shared by the two places that offer it: the
   * table's filter bar, and the action on the "Queue complete" alert.
   *
   * One definition because the progress line is the whole point and it is easy to fix
   * in one place and leave the other dead. Reviewed documents are not held client-side
   * — the server omits them unless asked — so the reveal costs a queue reload, slow
   * enough on a large set to look like a dead click. The alert stays up until that
   * reply lands, so without the progress line its button would simply vanish.
   *
   * Null once the queue in hand includes reviewed documents: the rows themselves are
   * the confirmation.
   */
  const showReviewedControl = !showReviewed ? (
    <Button iconName="status-positive" onClick={revealReviewed}>
      <FormattedMessage {...messages.showReviewed} />
    </Button>
  ) : isLoading && !queueIncludesReviewed ? (
    <Box fontSize="body-s" color="text-body-secondary">
      <Spinner /> <FormattedMessage {...messages.loadingReviewed} />
    </Box>
  ) : null;

  if (!roleLoading && !canAnnotate) {
    return (
      <ContentLayout
        header={
          <Header variant="h1">
            <FormattedMessage {...messages.editTitle} />
          </Header>
        }
      >
        <Alert type="error" header={intl.formatMessage(messages.notAvailableHeader)}>
          <FormattedMessage {...messages.notAvailableBody} />
        </Alert>
      </ContentLayout>
    );
  }

  const errorText =
    error === null
      ? null
      : error.kind === 'missing'
        ? intl.formatMessage(messages.queueMissing)
        : error.kind === 'denied'
          ? intl.formatMessage(messages.queueDenied)
          : describeApiError(error.cause, messages.actionLoadQueue, intl);

  // A stored estimate confidence this version does not know is shown as the server sent it.
  const evidenceNote = (confidence: string): string => {
    switch (confidence) {
      case 'prior':
        return intl.formatMessage(messages.evidencePrior);
      case 'measured':
        return intl.formatMessage(messages.evidenceMeasured);
      case 'partially-measured':
        return intl.formatMessage(messages.evidencePartiallyMeasured);
      case 'unreliable':
        return intl.formatMessage(messages.evidenceUnreliable);
      default:
        return intl.formatMessage(messages.evidenceOther, { confidence: confidence.replace('-', ' ') });
    }
  };

  const statusOptions: SelectProps.Option[] = STATUS_FILTER_OPTIONS.map((o) => ({ value: o.value, label: intl.formatMessage(o.label) }));

  // Queue counts over the documents still to complete: pending (unassigned), assigned.
  const openDocs = (queue?.documents ?? []).filter((d) => !isDone(d));
  // Each listed Annotator with the open documents assigned to them, as on a Production queue.
  const assignedCounts = new Map<string, number>();
  openDocs.forEach((d) => d.assignedTo && assignedCounts.set(d.assignedTo, (assignedCounts.get(d.assignedTo) ?? 0) + 1));
  const annotatorRows = queueAnnotatorRows(
    eligibleAnnotators ?? [],
    [...assignedCounts].map(([email, claimed]) => ({ email, claimed })),
  );
  const pendingCount = openDocs.filter((d) => !d.assignedTo).length;
  const assignedCount = openDocs.filter((d) => d.assignedTo).length;
  const annotatorCount = new Set(openDocs.map((d) => d.assignedTo).filter(Boolean)).size;

  return (
    <ContentLayout
      header={
        <SpaceBetween size="xs">
          <Header
            variant="h1"
            description={
              <>
                <FormattedMessage {...messages.pageDescription} />
                {draft && (
                  <>
                    {' '}
                    <VersionBadge text={versionBadgeLabel(intl, draft)} hover={draftBadgeHoverText(intl, draft)} />
                  </>
                )}
              </>
            }
            actions={
              <SpaceBetween direction="horizontal" size="xs" alignItems="center">
                {isAdmin && (
                  <Button iconName="settings" onClick={() => void openSettings()}>
                    <FormattedMessage {...messages.settings} />
                  </Button>
                )}
                {!isAnnotatorOnly && (
                  <CopyToClipboard
                    variant="button"
                    copyButtonText={intl.formatMessage(messages.copyLink)}
                    textToCopy={queueLink}
                    copySuccessText={intl.formatMessage(messages.linkCopied)}
                    copyErrorText={intl.formatMessage(messages.copyFailed)}
                  />
                )}
              </SpaceBetween>
            }
          >
            {intl.formatMessage(messages.title, { name: queue?.name || testSetId })}
          </Header>
        </SpaceBetween>
      }
    >
      <SpaceBetween size="l">
        {!testSetBucket && (
          <Alert type="error">
            <FormattedMessage {...messages.bucketMissing} />
          </Alert>
        )}
        {errorText && (
          <Alert
            type="error"
            action={
              <Button onClick={() => void loadQueue()}>
                <FormattedMessage {...messages.retry} />
              </Button>
            }
          >
            {errorText}
          </Alert>
        )}
        {/* Not an error, since the set is still annotatable, but working toward v5 while
            believing you are adding to v2 is worth interrupting for. A stale version
            implies an open draft (staleLinkVersion compares against it). */}
        {staleLinkVersion && draft && (
          <Alert type="warning" header={intl.formatMessage(messages.staleHeader, { version: staleLinkVersion })}>
            <FormattedMessage
              {...(isAnnotatorOnly ? messages.staleBody : messages.staleBodyWithCopy)}
              values={{ version: draft.draftVersion }}
            />
          </Alert>
        )}

        {queue && (
          <QueueProgress
            count={completedDocs}
            total={queue.totalDocs}
            countLabel={PROGRESS_COUNT}
            description={intl.formatMessage(messages.progressDescription)}
          />
        )}

        {queue && (
          <Container
            header={
              <Header variant="h2">
                <FormattedMessage {...messages.keyMetrics} />
              </Header>
            }
          >
            <SpaceBetween size="l">
              {/* One grid for every metric, so a second row stays in the first row's columns. */}
              <ColumnLayout columns={4} variant="text-grid">
                {metric(
                  intl.formatMessage(messages.metricStatus),
                  formatPercent(progressPct / 100, locale, { fractionDigits: 0 }),
                  intl.formatMessage(messages.statusNote, { completed: completedDocs, total: queue.totalDocs }),
                )}
                {metric(intl.formatMessage(messages.metricPending), pendingCount, intl.formatMessage(messages.pendingNote))}
                {metric(intl.formatMessage(messages.metricAssigned), assignedCount, intl.formatMessage(messages.assignedNote))}
                {metric(intl.formatMessage(messages.metricAnnotators), annotatorCount, intl.formatMessage(messages.annotatorsNote))}
                {impact &&
                  metric(
                    intl.formatMessage(messages.metricAccuracy),
                    formatPct(1 - impact.baselineError, locale, estimateDecimals),
                    impact.residualError < impact.baselineError
                      ? intl.formatMessage(messages.accuracyAfterReview, {
                          accuracy: formatPct(1 - impact.residualError, locale, estimateDecimals),
                        })
                      : intl.formatMessage(messages.accuracyRefine),
                  )}
                {impact &&
                  metric(
                    intl.formatMessage(messages.metricEvidence),
                    formatNumber(impact.totalObservations),
                    /* `prior` means the number comes from other sets; reviewing changes that. */
                    evidenceNote(impact.estimateConfidence),
                  )}
              </ColumnLayout>
              {/* Worst-first ordering only ranks the documents inspected so far. */}
              {queue.inspectedDocs != null && queue.inspectedDocs < queue.totalDocs && (
                <Box fontSize="body-s" color="text-body-secondary">
                  <FormattedMessage {...messages.orderingCovers} values={{ inspected: queue.inspectedDocs, total: queue.totalDocs }} />
                </Box>
              )}
            </SpaceBetween>
          </Container>
        )}

        {isAdmin && queue && <QueueAnnotatorsTable rows={annotatorRows} loading={eligibleAnnotators == null} />}

        {labelJobRunning && (
          <Alert type="info" header={intl.formatMessage(messages.labelingHeader)}>
            <SpaceBetween size="xs">
              <Box>
                <FormattedMessage
                  {...messages.labelingProgress}
                  values={{ labeled: queue?.labelJobLabeled ?? 0, total: queue?.labelJobTotal ?? 0 }}
                />
              </Box>
              {queue?.documents.length === 0 && (
                <Box fontSize="body-s" color="text-body-secondary">
                  <FormattedMessage {...messages.labelingEmpty} />
                </Box>
              )}
            </SpaceBetween>
          </Alert>
        )}

        {summariesBuilding && (
          <Alert type="info" header={intl.formatMessage(messages.preparingHeader)}>
            <FormattedMessage {...messages.preparingBody} values={{ ready: queue?.documents.length ?? 0, total: queue?.totalDocs ?? 0 }} />
          </Alert>
        )}

        {isLoading && !queue && (
          <Box textAlign="center" padding="xl">
            <Spinner /> <FormattedMessage {...messages.loadingQueue} />
          </Box>
        )}

        {queue && queue.documents.length === 0 && !error && !labelJobRunning && !summariesBuilding && (
          <Alert type="success" header={intl.formatMessage(messages.completeHeader)} action={showReviewedControl}>
            <FormattedMessage {...messages.completeBody} />
          </Alert>
        )}

        {queue && queue.documents.length > 0 && (
          <Table
            variant="container"
            items={pagedQueue}
            trackBy="objectKey"
            sortingColumn={annotatorSort ? ANNOTATOR_SORTING_COLUMN : undefined}
            sortingDescending={annotatorSort?.descending ?? false}
            onSortingChange={({ detail }) => {
              setAnnotatorSort({ descending: detail.isDescending ?? false });
              setQueuePage(1);
            }}
            loading={isLoading}
            loadingText={intl.formatMessage(messages.tableLoading)}
            selectionType={isAdmin || claimsWork ? 'multi' : undefined}
            // An Annotator selects documents to claim, so only claimable rows can be picked.
            isItemDisabled={isAdmin ? undefined : (item) => !isClaimable(item)}
            selectedItems={selectedRows}
            onSelectionChange={({ detail }) => setSelectedRows(detail.selectedItems)}
            ariaLabels={{
              selectionGroupLabel: intl.formatMessage(messages.selectionGroup),
              allItemsSelectionLabel: () => intl.formatMessage(messages.selectAll),
              itemSelectionLabel: (_, item) => intl.formatMessage(messages.selectItem, { name: item.objectKey }),
            }}
            header={
              <Header
                counter={`(${formatNumber(filteredQueue.length)})`}
                description={intl.formatMessage(
                  isAdmin ? messages.tableDescriptionAdmin : claimsWork ? messages.tableDescriptionClaim : messages.tableDescription,
                )}
                actions={
                  claimsWork ? (
                    <Button
                      variant="primary"
                      disabled={claimable.length === 0 || bulkBusy !== null || claimingKey !== null}
                      disabledReason={claimable.length === 0 ? intl.formatMessage(messages.claimDisabled) : undefined}
                      loading={bulkBusy === 'claim'}
                      onClick={() => void handleBulkClaim()}
                    >
                      {claimable.length > 0
                        ? intl.formatMessage(messages.claimCount, { count: claimable.length })
                        : intl.formatMessage(messages.claim)}
                    </Button>
                  ) : (
                    isAdmin && (
                      <SpaceBetween direction="horizontal" size="xs">
                        <Button
                          disabled={unassignable.length === 0 || bulkBusy !== null}
                          disabledReason={unassignable.length === 0 ? intl.formatMessage(messages.unassignDisabled) : undefined}
                          loading={bulkBusy === 'unassign'}
                          onClick={() => void handleUnassign()}
                        >
                          {unassignable.length > 0
                            ? intl.formatMessage(messages.unassignCount, { count: unassignable.length })
                            : intl.formatMessage(messages.unassign)}
                        </Button>
                        <Button
                          variant="primary"
                          disabled={assignable.length === 0 || bulkBusy !== null}
                          disabledReason={assignable.length === 0 ? intl.formatMessage(messages.assignDisabled) : undefined}
                          onClick={() => void openAssign()}
                        >
                          {assignable.length > 0
                            ? intl.formatMessage(messages.assignToCount, { count: assignable.length })
                            : intl.formatMessage(messages.assignTo)}
                        </Button>
                      </SpaceBetween>
                    )
                  )
                }
              >
                <FormattedMessage {...messages.documents} />
              </Header>
            }
            filter={
              <SpaceBetween direction="horizontal" size="xs" alignItems="center">
                <TextFilter
                  filteringText={queueFilter}
                  filteringPlaceholder={intl.formatMessage(messages.findDocument)}
                  filteringAriaLabel={intl.formatMessage(messages.findDocument)}
                  onChange={({ detail }) => {
                    setQueueFilter(detail.filteringText);
                    setQueuePage(1);
                  }}
                  countText={queueFilter ? intl.formatMessage(messages.matches, { count: filteredQueue.length }) : ''}
                />
                <Select
                  selectedOption={statusOptions.find((o) => o.value === statusFilter) ?? statusOptions[0]}
                  onChange={({ detail }) => {
                    setStatusFilter(detail.selectedOption.value as DocStatusFilter);
                    setQueuePage(1);
                  }}
                  options={statusOptions}
                  ariaLabel={intl.formatMessage(messages.filterByStatus)}
                />
                {showReviewedControl}
              </SpaceBetween>
            }
            columnDefinitions={[
              {
                id: 'document',
                header: intl.formatMessage(messages.colDocument),
                isRowHeader: true,
                cell: (item) => <Link href={testSetAnnotateHref(testSetId, item.objectKey, itemOrigin)}>{item.objectKey}</Link>,
              },
              { id: 'labels', header: intl.formatMessage(messages.colLabels), cell: (item) => renderLabelSource(item.labelSource) ?? '—' },
              {
                id: 'confidence',
                header: intl.formatMessage(messages.colConfidence),
                cell: (item) =>
                  renderAlertCount(item.alertCount, item.fieldCount, item.minConfidence, item.confidenceThreshold, locale) ?? '—',
              },
              {
                id: 'annotator',
                header: intl.formatMessage(messages.colAnnotator),
                sortingField: ANNOTATOR_SORTING_COLUMN.sortingField,
                cell: (item) => item.assignedTo ?? '—',
              },
              {
                id: 'actions',
                header: (
                  <span className="idp-visually-hidden">
                    <FormattedMessage {...messages.colActions} />
                  </span>
                ),
                width: 60,
                cell: (item) => (
                  <ButtonDropdown
                    variant="inline-icon"
                    ariaLabel={intl.formatMessage(messages.rowActions, { name: item.objectKey })}
                    expandToViewport
                    loading={claimingKey === item.objectKey}
                    items={[
                      { id: 'view', text: intl.formatMessage(messages.view) },
                      { id: 'annotate', text: intl.formatMessage(messages.edit) },
                      ...(claimsWork
                        ? [
                            {
                              id: 'claim',
                              text: intl.formatMessage(messages.claim),
                              disabled: !isClaimable(item) || claimingKey !== null || bulkBusy !== null,
                              disabledReason: item.claimedByMe
                                ? intl.formatMessage(messages.assignedToYou)
                                : item.assignedTo
                                  ? intl.formatMessage(messages.assignedTo, { email: item.assignedTo })
                                  : isDone(item)
                                    ? intl.formatMessage(messages.documentComplete)
                                    : claimingKey !== null
                                      ? intl.formatMessage(messages.claiming)
                                      : undefined,
                            },
                          ]
                        : []),
                      ...(isAdmin
                        ? [
                            { id: 'assign', text: intl.formatMessage(item.assignedTo ? messages.reassign : messages.assign) },
                            { id: 'delete', text: intl.formatMessage(messages.delete) },
                          ]
                        : []),
                    ]}
                    onItemClick={({ detail }) => onRowAction(item, detail.id)}
                  />
                ),
              },
            ]}
            empty={
              <Box textAlign="center">
                <SpaceBetween size="xs">
                  <Box>
                    {queueFilter
                      ? queueEmptyText(intl, queueFilter)
                      : !queue?.totalDocs
                        ? intl.formatMessage(messages.emptyNoDocuments)
                        : intl.formatMessage(messages.emptyFiltered)}
                  </Box>
                  {/* A search can come up empty because the status filter hides reviewed
                      documents; say so, since the reveal is in the filter bar above. */}
                  {queueFilter && !showReviewed && (
                    <Box fontSize="body-s" color="text-body-secondary">
                      <FormattedMessage {...annotationEditMessages.reviewedHiddenHint} />
                    </Box>
                  )}
                </SpaceBetween>
              </Box>
            }
            pagination={
              queuePageCount > 1 && (
                <Pagination
                  currentPageIndex={queuePage}
                  pagesCount={queuePageCount}
                  onChange={({ detail }) => setQueuePage(detail.currentPageIndex)}
                  ariaLabels={paginationLabels}
                />
              )
            }
          />
        )}
      </SpaceBetween>
      <Modal
        visible={!!deleting}
        onDismiss={() => setDeleting(null)}
        header={intl.formatMessage(messages.deleteHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setDeleting(null)}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button variant="primary" loading={deleteBusy} onClick={() => void confirmDelete()}>
                <FormattedMessage {...messages.delete} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        {deleting ? <FormattedMessage {...messages.deleteBody} values={{ name: deleting.objectKey }} /> : null}
      </Modal>
      <QueueDefinitionModal
        visible={!!settingsTarget}
        queue={null}
        testSet={settingsTarget}
        existingIds={[]}
        annotators={candidates}
        annotatorsLoading={false}
        onDismiss={() => setSettingsTarget(null)}
        onSaved={(_, saved) => {
          setSuccessMessage(intl.formatMessage(messages.settingsSaved));
          setSettingsTarget(null);
          if (saved) setEligibleAnnotators([...(saved.eligibleAnnotators ?? [])]);
          void loadQueue();
        }}
      />
      <AssignModal
        visible={assignOpen}
        count={assignable.length}
        documentLabel={assignable.length === 1 ? assignable[0].objectKey : undefined}
        currentAssignee={sharedAssignee}
        candidates={candidates}
        candidatesLoading={candidatesLoading}
        loading={bulkBusy === 'assign'}
        onDismiss={() => setAssignOpen(false)}
        onConfirm={(email) => void handleAssign(email)}
      />
    </ContentLayout>
  );
};

/** A test set's queue page. An item opens in the edit screen (`TestSetItemEdit`), which the route renders. */
const AnnotationWorkspace = ({ onName }: AnnotationQueuePageProps): React.JSX.Element => <AnnotationQueuePage onName={onName} />;

export default AnnotationWorkspace;
