// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * TestSetDetail — list a test set's documents (route: /test-studio/sets/:testSetId).
 *
 * Mirrors the Document List structure of the main app: each row links to the
 * document's Test Studio item (its edit page), where its ground truth is read and
 * edited.
 */

import React, { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { useNavigate, useParams } from 'react-router';
import {
  defineMessages,
  FormattedMessage,
  useIntl,
  type IntlShape,
  type MessageTag,
  type MessageValue,
  type NoMessageValues,
} from 'react-intl';
import {
  Alert,
  AppLayout,
  Badge,
  Box,
  BreadcrumbGroup,
  Button,
  ButtonDropdown,
  ContentLayout,
  ExpandableSection,
  FormField,
  Header,
  Icon,
  Input,
  Link,
  Modal,
  Pagination,
  Popover,
  SpaceBetween,
  StatusIndicator,
  Table,
  type TableProps,
  TextFilter,
} from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../../api/client-shim';
import {
  getTestSetDocuments,
  getTestSetVersions,
  generateDraftLabels,
  getDraftLabelJob,
  clearDraftLabels,
  publishTestSetVersion,
  resetTestSetLabels,
  removeDocumentsFromTestSet,
} from '../../graphql/generated';
import useAppContext from '../../contexts/app';
import { getErrorMessage } from '../../utils/errorUtils';
import { describeServerText, extractGraphQLErrorMessage, isRefusedPageToken } from '../../hooks/utils/graphql-error';
import ListRestartAlert from '../common/ListRestartAlert';
import useSettingsContext from '../../contexts/settings';
import useUserRole from '../../hooks/use-user-role';
import useSyntheticDataGenerator from '../../hooks/use-synthetic-data-generator';
import Navigation from '../genaiidp-layout/navigation';
import { LABEL_SOURCE_BADGES, editGroundTruthMessages, useAppLayoutLabels } from '../common/labels';
import { TEST_STUDIO_PATH, testSetAnnotateHref, testSetReviewedHref } from '../../routes/constants';
import TestDocThumbnail from './TestDocThumbnail';
import ReviewEffortModal from './ReviewEffortModal';
import GenerateDraftLabelsModal from './GenerateDraftLabelsModal';
import GenerateSyntheticDataModal from './GenerateSyntheticDataModal';
import AddDocumentsModals, { type AddDocumentsMode } from './AddDocumentsModals';
import PublishVersionModal, { type PublishVersionInput } from './PublishVersionModal';
import RemoveDocumentsModal from './RemoveDocumentsModal';
import type { TestSetDocumentSectionRef } from '../edit-screen/test-set-editor-slots';
import { createLatestResponseGuard } from './latestResponseOnly';
import { formatFixed, formatPercent, useFormatters } from '../../i18n/format';
import type { Locale } from '../../i18n/locales';

const client = generateClient();
const logger = new ConsoleLogger('TestSetDetail');

type Bold = { readonly b: MessageTag };

const messages = defineMessages<{
  generateWritersOnly: NoMessageValues;
  unlabeledBadge: NoMessageValues;
  tierGold: NoMessageValues;
  tierSilver: NoMessageValues;
  tierBronze: NoMessageValues;
  tierUnrated: NoMessageValues;
  legendHeader: NoMessageValues;
  legendIntro: NoMessageValues;
  legendGold: { readonly tier: MessageValue };
  legendSilver: { readonly tier: MessageValue };
  legendBronze: { readonly tier: MessageValue };
  legendUnrated: { readonly tier: MessageValue };
  legendAuthored: NoMessageValues;
  legendTrigger: NoMessageValues;
  estimating: NoMessageValues;
  noEstimateForGroundTruth: NoMessageValues;
  accuracyGroundTruth: NoMessageValues;
  notAssessed: NoMessageValues;
  estimatedAccuracy: { readonly accuracy: string };
  notRated: NoMessageValues;
  lowestConfidence: { readonly confidence: MessageValue };
  alertsDefaultThreshold: NoMessageValues;
  alertsConfiguredThreshold: { readonly threshold: string };
  noneFlagged: { readonly fields: number };
  someFlagged: { readonly alerts: number; readonly fields: number };
  reviewed: NoMessageValues;
  awaitingReview: NoMessageValues;
  reviewStateUnlabeled: NoMessageValues;
  reviewStateGroundTruth: NoMessageValues;
  sizeBytes: { readonly size: number };
  sizeKilobytes: { readonly size: string };
  sizeMegabytes: { readonly size: string };
  loadFailed: NoMessageValues;
  stillAdding: NoMessageValues;
  documentsArriving: { readonly count: number };
  generatingInto: NoMessageValues;
  generationComplete: NoMessageValues;
  generationFailed: { readonly error: MessageValue };
  unknownError: NoMessageValues;
  generationProgress: { readonly status: string };
  removed: { readonly count: number };
  removeFailed: { readonly error: string };
  publishedMovedReference: { readonly version: number | string };
  publishedKeptReference: { readonly version: number | string };
  allLabelsReset: NoMessageValues;
  resetFailed: NoMessageValues;
  draftLabelsCleared: NoMessageValues;
  clearFailed: NoMessageValues;
  startLabelingFailed: NoMessageValues;
  labelingFailedWithReason: { readonly error: string };
  labelingFailed: NoMessageValues;
  clearedNotice: { readonly result: MessageValue };
  addSubmitted: { readonly message: string };
  blockedLoading: NoMessageValues;
  blockedLabeling: NoMessageValues;
  blockedFailed: NoMessageValues;
  blockedInFlux: { readonly status: string; readonly rawStatus: string };
  blockedEmpty: NoMessageValues;
  descriptionConfidence: NoMessageValues;
  descriptionSortMatches: NoMessageValues;
  descriptionSortPage: NoMessageValues;
  descriptionTruncated: { readonly count: number };
  counterRows: { readonly count: number };
  counterRowsOfTotal: { readonly shown: number; readonly total: number };
  counterMatching: { readonly matches: number };
  counterMatchingAtLeast: { readonly matches: number };
  counterRowsOfMatching: { readonly shown: number; readonly matches: number };
  counterRowsOfMatchingAtLeast: { readonly shown: number; readonly matches: number };
  breadcrumbTestStudio: NoMessageValues;
  pageDescription: NoMessageValues;
  publishVersion: NoMessageValues;
  pageTitle: { readonly testSetId: string };
  labelingInProgress: { readonly labeled: number; readonly total: number };
  labelingSkipping: { readonly count: number };
  labelingComplete: { readonly labeled: number };
  labelingCompleteWithSkips: { readonly labeled: number; readonly skipped: number };
  sortByName: NoMessageValues;
  sortWorstFirst: NoMessageValues;
  addFromProcessed: NoMessageValues;
  addFromBucket: NoMessageValues;
  administratorsOnly: NoMessageValues;
  addFromZip: NoMessageValues;
  addGenerate: NoMessageValues;
  generatorMissing: NoMessageValues;
  addDocuments: NoMessageValues;
  generateDraftLabelsButton: NoMessageValues;
  clearDraftLabelsButton: NoMessageValues;
  selectToRemove: NoMessageValues;
  waitForLabeling: NoMessageValues;
  remove: NoMessageValues;
  refresh: NoMessageValues;
  documentsHeader: NoMessageValues;
  columnPreview: NoMessageValues;
  columnDocument: NoMessageValues;
  columnExtractionLabels: NoMessageValues;
  columnConfidenceAlerts: NoMessageValues;
  columnReviewState: NoMessageValues;
  columnSize: NoMessageValues;
  columnLastModified: NoMessageValues;
  columnGtSections: NoMessageValues;
  edit: NoMessageValues;
  selectionGroup: NoMessageValues;
  selectAllOnPage: NoMessageValues;
  selectDocument: { readonly name: string };
  loadingDocuments: NoMessageValues;
  findDocuments: NoMessageValues;
  noDocuments: NoMessageValues;
  noMatch: { readonly search: string };
  emptySet: NoMessageValues;
  clearDraftsHeader: NoMessageValues;
  cancel: NoMessageValues;
  deleteDraftLabels: NoMessageValues;
  clearDraftsBody: NoMessageValues;
  clearDraftsKept: Bold;
  advanced: NoMessageValues;
  resetHeader: NoMessageValues;
  resetBody: Bold;
  resetNoUndo: NoMessageValues;
  resetConfirmLabel: Bold & { readonly testSetId: string };
  resetAllLabels: NoMessageValues;
}>({
  generateWritersOnly: {
    id: 'testStudio.testSetDetail.generateWritersOnly',
    defaultMessage: 'Admins and Authors only',
    description:
      "Reason shown on the disabled Generate synthetic documents item of a test set's Add documents menu, for a user who is not an Admin or Author.",
  },
  unlabeledBadge: {
    id: 'testStudio.testSetDetail.unlabeledBadge',
    defaultMessage: 'Unlabeled',
    description:
      'Badge in the Extraction labels column of a test set document (and of the draft labels and annotation screens): the document has no labels yet. Short.',
  },
  tierGold: {
    id: 'testStudio.testSetDetail.tierGold',
    defaultMessage: 'Gold',
    description:
      "Name of the highest label-quality tier of a test set, in a badge of the Test Sets list's estimated label accuracy column and its legend. Short; the tiers are Gold, Silver, Bronze, Unrated.",
  },
  tierSilver: {
    id: 'testStudio.testSetDetail.tierSilver',
    defaultMessage: 'Silver',
    description: 'Name of the second label-quality tier of a test set, in a badge (see Gold). Short.',
  },
  tierBronze: {
    id: 'testStudio.testSetDetail.tierBronze',
    defaultMessage: 'Bronze',
    description: 'Name of the third label-quality tier of a test set, in a badge (see Gold). Short.',
  },
  tierUnrated: {
    id: 'testStudio.testSetDetail.tierUnrated',
    defaultMessage: 'Unrated',
    description:
      'Name of the label-quality tier of a test set whose confidence does not rank errors, so no accuracy is claimed. In a badge (see Gold). Short.',
  },
  legendHeader: {
    id: 'testStudio.testSetDetail.legendHeader',
    defaultMessage: 'Estimated label accuracy',
    description: "Header of the popover that explains the label-quality tiers, opened from the Test Sets list's accuracy column header.",
  },
  legendIntro: {
    id: 'testStudio.testSetDetail.legendIntro',
    defaultMessage:
      'An estimate of how often these labels are right, inferred from the confidence scores of the run that produced them. It is not a measurement against a known answer — a tier is earned from evidence on this set, never asserted.',
    description: 'First paragraph of the label-quality tiers popover: what the estimated label accuracy is.',
  },
  legendGold: {
    id: 'testStudio.testSetDetail.legendGold',
    defaultMessage: '{tier} — at least 99%, measured on this set rather than extrapolated.',
    description: 'Label-quality tiers popover: what the Gold tier means. {tier} is the Gold badge.',
  },
  legendSilver: {
    id: 'testStudio.testSetDetail.legendSilver',
    defaultMessage: '{tier} — at least 95%, with the confidence curve at least partly measured here.',
    description: 'Label-quality tiers popover: what the Silver tier means. {tier} is the Silver badge.',
  },
  legendBronze: {
    id: 'testStudio.testSetDetail.legendBronze',
    defaultMessage: '{tier} — below 95%, or still estimated from a cross-set prior. Review or score the set to earn a higher tier.',
    description: 'Label-quality tiers popover: what the Bronze tier means. {tier} is the Bronze badge.',
  },
  legendUnrated: {
    id: 'testStudio.testSetDetail.legendUnrated',
    defaultMessage:
      '{tier} — confidence does not rank errors on this set, so no accuracy claim is defensible. Reviewing only a subset would not be meaningful.',
    description: 'Label-quality tiers popover: what the Unrated tier means. {tier} is the Unrated badge.',
  },
  legendAuthored: {
    id: 'testStudio.testSetDetail.legendAuthored',
    defaultMessage:
      'A set whose labels you uploaded or authored by hand is the reference other runs are scored against, so a low figure here is a statement about the confidence data behind the estimate, not about those labels. Where no estimate exists at all, the column says so rather than implying one.',
    description: 'Last paragraph of the label-quality tiers popover: how to read the figure for a set of hand-made ground truth.',
  },
  legendTrigger: {
    id: 'testStudio.testSetDetail.legendTrigger',
    defaultMessage: 'Est. label accuracy',
    description:
      'Column header of the Test Sets list that opens the label-quality tiers popover. "Est." is short for estimated. Tight: a column header.',
  },
  estimating: {
    id: 'testStudio.testSetDetail.estimating',
    defaultMessage: 'Estimating',
    description: "Test Sets list, estimated label accuracy cell: the set's estimate is still being requested. Short.",
  },
  noEstimateForGroundTruth: {
    id: 'testStudio.testSetDetail.noEstimateForGroundTruth',
    defaultMessage:
      'No accuracy estimate was returned for this set. Its labels are the reference other runs are scored against, so the absence is not a low rating — there is simply no confidence data here to infer a figure from.',
    description:
      'Test Sets list: popover of the Ground truth badge in the estimated label accuracy cell of a set of hand-made labels, which has no estimate.',
  },
  accuracyGroundTruth: {
    id: 'testStudio.testSetDetail.accuracyGroundTruth',
    defaultMessage: 'Ground truth',
    description:
      'Test Sets list, estimated label accuracy cell: badge of a set whose labels are hand-made ground truth, so there is nothing to estimate. Short.',
  },
  notAssessed: {
    id: 'testStudio.testSetDetail.notAssessed',
    defaultMessage: 'Not assessed yet',
    description: 'Test Sets list, estimated label accuracy cell: a set of machine-drafted labels that has no estimate yet.',
  },
  estimatedAccuracy: {
    id: 'testStudio.testSetDetail.estimatedAccuracy',
    defaultMessage: '{accuracy} est.',
    description:
      'Test Sets list, estimated label accuracy cell: the estimated share of correct labels, beside the tier badge. {accuracy} is a formatted percentage such as "98.2%". "est." is short for estimated. Tight.',
  },
  notRated: {
    id: 'testStudio.testSetDetail.notRated',
    defaultMessage: 'Not rated',
    description: 'Test Sets list, estimated label accuracy cell: the set has a tier but no accuracy figure that can be claimed. Short.',
  },
  lowestConfidence: {
    id: 'testStudio.testSetDetail.lowestConfidence',
    defaultMessage: 'Lowest field confidence: {confidence}',
    description:
      'Popover of a confidence alerts cell (test set page, annotation screen). {confidence} is the lowest confidence of the document, a coloured percentage, or "-" when there is none.',
  },
  alertsDefaultThreshold: {
    id: 'testStudio.testSetDetail.alertsDefaultThreshold',
    defaultMessage: 'Alerts count fields below the default 80% threshold.',
    description: 'Popover of a confidence alerts cell: how alerts are counted when the result names no threshold.',
  },
  alertsConfiguredThreshold: {
    id: 'testStudio.testSetDetail.alertsConfiguredThreshold',
    defaultMessage: 'Alerts count fields below their configured threshold ({threshold}).',
    description:
      'Popover of a confidence alerts cell: how alerts are counted. {threshold} is the configured threshold, a formatted percentage.',
  },
  noneFlagged: {
    id: 'testStudio.testSetDetail.noneFlagged',
    defaultMessage: 'None of {fields, plural, one {# field} other {# fields}} flagged',
    description:
      "Confidence alerts cell of a test set document (test set page, annotation screen): none of the document's extracted fields is below its confidence threshold. {fields} is the number of fields.",
  },
  someFlagged: {
    id: 'testStudio.testSetDetail.someFlagged',
    defaultMessage: '{alerts, number} of {fields, plural, one {# field} other {# fields}} flagged',
    description:
      "Confidence alerts cell of a test set document: {alerts} of the document's {fields} extracted fields are below their confidence threshold and need a human.",
  },
  reviewed: {
    id: 'testStudio.testSetDetail.reviewed',
    defaultMessage: 'Reviewed',
    description: 'Review state column of a test set document: a person reviewed its labels. Short.',
  },
  awaitingReview: {
    id: 'testStudio.testSetDetail.awaitingReview',
    defaultMessage: 'Awaiting review',
    description: 'Review state column of a test set document: it has machine-drafted labels that nobody has reviewed yet. Short.',
  },
  reviewStateUnlabeled: {
    id: 'testStudio.testSetDetail.reviewStateUnlabeled',
    defaultMessage: 'Unlabeled',
    description: 'Review state column of a test set document: it has no labels yet. Short.',
  },
  reviewStateGroundTruth: {
    id: 'testStudio.testSetDetail.reviewStateGroundTruth',
    defaultMessage: 'Ground truth',
    description: 'Review state column of a test set document: its labels were uploaded or generated, so there is nothing to review. Short.',
  },
  sizeBytes: {
    id: 'testStudio.testSetDetail.sizeBytes',
    defaultMessage: '{size} B',
    description: "Test set page, Size column: a document's size in bytes. {size} is the number. Tight.",
  },
  sizeKilobytes: {
    id: 'testStudio.testSetDetail.sizeKilobytes',
    defaultMessage: '{size} KB',
    description: "Test set page, Size column: a document's size in kilobytes. {size} is the formatted number. Tight.",
  },
  sizeMegabytes: {
    id: 'testStudio.testSetDetail.sizeMegabytes',
    defaultMessage: '{size} MB',
    description: "Test set page, Size column: a document's size in megabytes. {size} is the formatted number. Tight.",
  },
  loadFailed: {
    id: 'testStudio.testSetDetail.loadFailed',
    defaultMessage: 'Failed to load test set documents. Please try again.',
    description: "Error on a test set's page when its documents could not be loaded.",
  },
  stillAdding: {
    id: 'testStudio.testSetDetail.stillAdding',
    defaultMessage: 'Still adding documents. Refresh in a moment to see them.',
    description: "Notice on a test set's page when documents added from a bucket or a zip have not arrived after two minutes.",
  },
  documentsArriving: {
    id: 'testStudio.testSetDetail.documentsArriving',
    defaultMessage: 'Documents are arriving — this set now has {count, plural, one {# document} other {# documents}}.',
    description: "Notice on a test set's page once documents added from a bucket or a zip start to land. {count} is the set's new size.",
  },
  generatingInto: {
    id: 'testStudio.testSetDetail.generatingInto',
    defaultMessage: 'Generating documents into this set. They appear here when the job completes.',
    description: "Notice on a test set's page while synthetic documents are being generated into it.",
  },
  generationComplete: {
    id: 'testStudio.testSetDetail.generationComplete',
    defaultMessage: 'Generation complete — the new documents are in this set.',
    description: "Notice on a test set's page when generating synthetic documents into it finished.",
  },
  generationFailed: {
    id: 'testStudio.testSetDetail.generationFailed',
    defaultMessage: 'Generation failed: {error}',
    description:
      'Notice on a test set\'s page when generating synthetic documents into it failed. {error} is the job\'s own reason, as the generator sent it, or "unknown error".',
  },
  unknownError: {
    id: 'testStudio.testSetDetail.unknownError',
    defaultMessage: 'unknown error',
    description: 'The reason in "Generation failed: {error}" when the generator gave none. Lowercase, inside that sentence.',
  },
  generationProgress: {
    id: 'testStudio.testSetDetail.generationProgress',
    defaultMessage: 'Generating documents into this set: {status}',
    description:
      "Notice on a test set's page while synthetic documents are generated into it. {status} is the job's progress text, as the generator sent it.",
  },
  removed: {
    id: 'testStudio.testSetDetail.removed',
    defaultMessage: 'Removed {count, plural, one {# document} other {# documents}}.',
    description:
      "Notice on a test set's page after documents were removed from it, when the server gave no summary of its own. {count} is how many.",
  },
  removeFailed: {
    id: 'testStudio.testSetDetail.removeFailed',
    defaultMessage: 'Could not remove the documents: {error}',
    description: "Error on a test set's page when removing documents failed. {error} is the reason, as the server sent it.",
  },
  publishedMovedReference: {
    id: 'testStudio.testSetDetail.publishedMovedReference',
    defaultMessage: "Published version {version} and made it this set's active reference.",
    description:
      "Notice on a test set's page after a version was published and made the set's active reference. {version} is the version number.",
  },
  publishedKeptReference: {
    id: 'testStudio.testSetDetail.publishedKeptReference',
    defaultMessage: "Published version {version}. The set's active reference is unchanged.",
    description:
      "Notice on a test set's page after a version was published without moving the set's active reference. {version} is the version number.",
  },
  allLabelsReset: {
    id: 'testStudio.testSetDetail.allLabelsReset',
    defaultMessage: 'All labels reset.',
    description: "Notice on a test set's page after every label was reset, when the server gave no summary of its own.",
  },
  resetFailed: {
    id: 'testStudio.testSetDetail.resetFailed',
    defaultMessage: 'Failed to reset labels. Please try again.',
    description: "Error on a test set's page when resetting all labels failed.",
  },
  draftLabelsCleared: {
    id: 'testStudio.testSetDetail.draftLabelsCleared',
    defaultMessage: 'Draft labels cleared.',
    description: "Notice on a test set's page after its draft labels were cleared, when the server gave no summary of its own.",
  },
  clearFailed: {
    id: 'testStudio.testSetDetail.clearFailed',
    defaultMessage: 'Failed to clear draft labels. Please try again.',
    description: "Error on a test set's page when clearing the draft labels failed.",
  },
  startLabelingFailed: {
    id: 'testStudio.testSetDetail.startLabelingFailed',
    defaultMessage: 'Failed to start draft labeling. Please try again.',
    description: "Error on a test set's page when starting draft labeling failed and the server gave no reason.",
  },
  labelingFailedWithReason: {
    id: 'testStudio.testSetDetail.labelingFailedWithReason',
    defaultMessage: 'Draft labeling failed: {error}',
    description: "Error on a test set's page when the draft labeling job failed. {error} is the job's reason, as the server sent it.",
  },
  labelingFailed: {
    id: 'testStudio.testSetDetail.labelingFailed',
    defaultMessage: 'Draft labeling failed.',
    description: "Error on a test set's page when the draft labeling job failed without a reason.",
  },
  clearedNotice: {
    id: 'testStudio.testSetDetail.clearedNotice',
    defaultMessage: '{result} Generate draft labels again to re-label with a different configuration.',
    description:
      'Notice on a test set\'s page after its labels were cleared or reset. {result} is the server\'s summary, or "Draft labels cleared." / "All labels reset.".',
  },
  addSubmitted: {
    id: 'testStudio.testSetDetail.addSubmitted',
    defaultMessage: '{message} This list refreshes when they arrive.',
    description:
      "Notice on a test set's page after documents were sent to it from a bucket, a zip or processed documents. {message} is the Add documents dialog's own summary sentence.",
  },
  blockedLoading: {
    id: 'testStudio.testSetDetail.blockedLoading',
    defaultMessage: 'Loading this test set',
    description: 'Why the Publish version button of a test set page is disabled: the set is still loading.',
  },
  blockedLabeling: {
    id: 'testStudio.testSetDetail.blockedLabeling',
    defaultMessage: 'Wait for draft labeling to finish, so the version records a settled set of labels',
    description: 'Why the Publish version button of a test set page is disabled: draft labeling is running.',
  },
  blockedFailed: {
    id: 'testStudio.testSetDetail.blockedFailed',
    defaultMessage: 'This test set failed to build, so there is nothing settled to record',
    description: 'Why the Publish version button of a test set page is disabled: the set failed to build.',
  },
  blockedInFlux: {
    id: 'testStudio.testSetDetail.blockedInFlux',
    defaultMessage:
      'This test set is {status, select, QUEUED {queued} COPYING {copying} GENERATING {generating} UPDATING {updating} other {{rawStatus}}}. Wait for it to finish before recording a version.',
    description:
      "Why the Publish version button of a test set page is disabled: the set is still being written. {status} is the set's status code (QUEUED: waiting to start; COPYING: documents being copied in; GENERATING: synthetic documents being generated; UPDATING: documents being added); any other code is shown lowercase as {rawStatus}.",
  },
  blockedEmpty: {
    id: 'testStudio.testSetDetail.blockedEmpty',
    defaultMessage: 'This test set has no documents to publish',
    description: 'Why the Publish version button of a test set page is disabled: the set is empty.',
  },
  descriptionConfidence: {
    id: 'testStudio.testSetDetail.descriptionConfidence',
    defaultMessage: 'Confidence alerts are the fields below their configured threshold — review the documents with the most first.',
    description: "Description under the Documents table header of a test set's page, when its documents carry confidence scores.",
  },
  descriptionSortMatches: {
    id: 'testStudio.testSetDetail.descriptionSortMatches',
    defaultMessage: 'Sorting orders this page of matches, not all of them.',
    description: "Description under the Documents table header of a test set's page, under a search with more matches than one page.",
  },
  descriptionSortPage: {
    id: 'testStudio.testSetDetail.descriptionSortPage',
    defaultMessage: 'Sorting orders this page, not the whole set.',
    description: "Description under the Documents table header of a test set's page, when the set is larger than one page.",
  },
  descriptionTruncated: {
    id: 'testStudio.testSetDetail.descriptionTruncated',
    defaultMessage: 'This set is too large to search in full, so there may be matches beyond the {count, number} found. Narrow the search.',
    description:
      "Description under the Documents table header of a test set's page, when the search stopped before the end of the set. {count} is the number of matches found.",
  },
  counterRows: {
    id: 'testStudio.testSetDetail.counterRows',
    defaultMessage: '({count, number})',
    description: "Counter beside the Documents table header of a test set's page: the number of documents shown. Tight.",
  },
  counterRowsOfTotal: {
    id: 'testStudio.testSetDetail.counterRowsOfTotal',
    defaultMessage: '({shown, number} of {total, number})',
    description:
      "Counter beside the Documents table header of a test set's page: {shown} documents on this page of the set's {total}. Tight.",
  },
  counterMatching: {
    id: 'testStudio.testSetDetail.counterMatching',
    defaultMessage: '({matches, plural, one {# matching} other {# matching}})',
    description:
      "Counter beside the Documents table header of a test set's page under a search: {matches} documents of the set match. It is a plural so that a translation can agree its words with the number; the English is the same in both branches. Tight.",
  },
  counterMatchingAtLeast: {
    id: 'testStudio.testSetDetail.counterMatchingAtLeast',
    defaultMessage: '({matches, number}+ matching)',
    description:
      "Counter beside the Documents table header of a test set's page under a search that stopped early: at least {matches} documents match (the + says it). Tight.",
  },
  counterRowsOfMatching: {
    id: 'testStudio.testSetDetail.counterRowsOfMatching',
    defaultMessage: '({shown, number} of {matches, plural, one {# matching} other {# matching}})',
    description:
      "Counter beside the Documents table header of a test set's page under a search: {shown} documents on this page of the {matches} that match. {matches} is a plural so that a translation can agree its words with the number; the English is the same in both branches. Tight.",
  },
  counterRowsOfMatchingAtLeast: {
    id: 'testStudio.testSetDetail.counterRowsOfMatchingAtLeast',
    defaultMessage: '({shown, number} of {matches, number}+ matching)',
    description:
      "Counter beside the Documents table header of a test set's page under a search that stopped early: {shown} documents on this page of at least {matches} that match (the + says it). Tight.",
  },
  breadcrumbTestStudio: {
    id: 'testStudio.testSetDetail.breadcrumbTestStudio',
    defaultMessage: 'Test Studio',
    description: "Breadcrumb on a test set's page that leads back to the Test Studio's test sets. Product area name.",
  },
  pageDescription: {
    id: 'testStudio.testSetDetail.pageDescription',
    defaultMessage: "Browse this test set's documents and view or edit their ground truth",
    description: "Description under the header of a test set's page.",
  },
  publishVersion: {
    id: 'testStudio.testSetDetail.publishVersion',
    defaultMessage: 'Publish version',
    description: "Button in the header of a test set's page: opens the dialog that records a numbered version of the set. Short.",
  },
  pageTitle: {
    id: 'testStudio.testSetDetail.pageTitle',
    defaultMessage: 'Test Set: {testSetId}',
    description: "Header of a test set's page. {testSetId} is the set's name.",
  },
  labelingInProgress: {
    id: 'testStudio.testSetDetail.labelingInProgress',
    defaultMessage:
      'Draft labeling in progress — {labeled, number} of {total, plural, one {# document} other {# documents}} labeled. Labels appear here as they complete.',
    description: "Banner on a test set's page while draft labeling runs: {labeled} of the job's {total} documents have labels so far.",
  },
  labelingSkipping: {
    id: 'testStudio.testSetDetail.labelingSkipping',
    defaultMessage:
      'Skipping {count, plural, one {# document that already has ground truth} other {# documents that already have ground truth}}.',
    description: 'Second sentence of the draft labeling banner: {count} documents are left out because they already carry ground truth.',
  },
  labelingComplete: {
    id: 'testStudio.testSetDetail.labelingComplete',
    defaultMessage:
      'Draft labeling complete — {labeled, plural, one {# document} other {# documents}} labeled. Review the documents with the most confidence alerts first, then publish a version to freeze them as ground truth.',
    description: "Notice on a test set's page when draft labeling finished. {labeled} is how many documents got draft labels.",
  },
  labelingCompleteWithSkips: {
    id: 'testStudio.testSetDetail.labelingCompleteWithSkips',
    defaultMessage:
      'Draft labeling complete — {labeled, plural, one {# document} other {# documents}} labeled, {skipped, plural, one {# skipped} other {# skipped}} (already had ground truth). Review the documents with the most confidence alerts first, then publish a version to freeze them as ground truth.',
    description:
      "Notice on a test set's page when draft labeling finished. {labeled} is how many documents got draft labels; {skipped} how many were left out because they already had ground truth, a plural so that a translation can agree its words with the number (the English is the same in both branches).",
  },
  sortByName: {
    id: 'testStudio.testSetDetail.sortByName',
    defaultMessage: 'Sort by name',
    description:
      "Button above the Documents table of a test set's page: orders the documents by name instead of worst confidence first. Short.",
  },
  sortWorstFirst: {
    id: 'testStudio.testSetDetail.sortWorstFirst',
    defaultMessage: 'Sort worst-first',
    description: "Button above the Documents table of a test set's page: orders the documents by lowest confidence first. Short.",
  },
  addFromProcessed: {
    id: 'testStudio.testSetDetail.addFromProcessed',
    defaultMessage: 'From processed documents',
    description: "Item of the Add documents menu of a test set's page: add documents the pipeline already processed.",
  },
  addFromBucket: {
    id: 'testStudio.testSetDetail.addFromBucket',
    defaultMessage: 'From files in a bucket',
    description: "Item of the Add documents menu of a test set's page: add files that match a pattern in an S3 bucket.",
  },
  administratorsOnly: {
    id: 'testStudio.testSetDetail.administratorsOnly',
    defaultMessage: 'Administrators only',
    description:
      'Reason shown on the disabled "From files in a bucket" item of the Add documents menu, for a user who is not an administrator.',
  },
  addFromZip: {
    id: 'testStudio.testSetDetail.addFromZip',
    defaultMessage: 'From a zip upload',
    description: "Item of the Add documents menu of a test set's page: upload a zip of documents.",
  },
  addGenerate: {
    id: 'testStudio.testSetDetail.addGenerate',
    defaultMessage: 'Generate synthetic documents',
    description:
      "Item of the Add documents menu of a test set's page: generate synthetic documents into the set with the Test Set Generator extension.",
  },
  generatorMissing: {
    id: 'testStudio.testSetDetail.generatorMissing',
    defaultMessage: 'Install the Test Set Generator extension to generate documents.',
    description: 'Reason shown on the disabled "Generate synthetic documents" item when the Test Set Generator extension is not installed.',
  },
  addDocuments: {
    id: 'testStudio.testSetDetail.addDocuments',
    defaultMessage: 'Add documents',
    description: "Menu button above the Documents table of a test set's page. Short.",
  },
  // These two keys are not the names of the generateDraftLabels and clearDraftLabels operations:
  // test_page_role_operation_parity.py reads a key of `messages` as a call to the operation of
  // that name, and the queue page, open to Annotators, reads `messages` through renderLabelSource.
  generateDraftLabelsButton: {
    id: 'testStudio.testSetDetail.generateDraftLabels',
    defaultMessage: 'Generate draft labels',
    description: "Button above the Documents table of a test set's page: opens the dialog that drafts labels with a configuration. Short.",
  },
  clearDraftLabelsButton: {
    id: 'testStudio.testSetDetail.clearDraftLabels',
    defaultMessage: 'Clear draft labels',
    description: "Button above the Documents table of a test set's page: opens the dialog that deletes the machine-drafted labels. Short.",
  },
  selectToRemove: {
    id: 'testStudio.testSetDetail.selectToRemove',
    defaultMessage: 'Select documents to remove',
    description: 'Tooltip of the disabled Remove button above the Documents table: no document is selected.',
  },
  waitForLabeling: {
    id: 'testStudio.testSetDetail.waitForLabeling',
    defaultMessage: 'Wait for draft labeling to finish',
    description: 'Tooltip of the disabled Remove button above the Documents table: draft labeling is running.',
  },
  remove: {
    id: 'testStudio.testSetDetail.remove',
    defaultMessage: 'Remove',
    description: "Button above the Documents table of a test set's page: removes the selected documents from the set. Short.",
  },
  refresh: {
    id: 'testStudio.testSetDetail.refresh',
    defaultMessage: 'Refresh',
    description: "Button above the Documents table of a test set's page: loads the documents again. Short.",
  },
  documentsHeader: {
    id: 'testStudio.testSetDetail.documentsHeader',
    defaultMessage: 'Documents',
    description: "Header of the Documents table of a test set's page.",
  },
  columnPreview: {
    id: 'testStudio.testSetDetail.columnPreview',
    defaultMessage: 'Preview',
    description: "Column header of a test set's Documents table: a thumbnail of the first page. Tight.",
  },
  columnDocument: {
    id: 'testStudio.testSetDetail.columnDocument',
    defaultMessage: 'Document',
    description: "Column header of a test set's Documents table: the document's name. Tight.",
  },
  columnExtractionLabels: {
    id: 'testStudio.testSetDetail.columnExtractionLabels',
    defaultMessage: 'Extraction labels',
    description: "Column header of a test set's Documents table: where the labels of the extracted field values came from. Tight.",
  },
  columnConfidenceAlerts: {
    id: 'testStudio.testSetDetail.columnConfidenceAlerts',
    defaultMessage: 'Confidence alerts',
    description: "Column header of a test set's Documents table: how many fields are below their confidence threshold. Tight.",
  },
  columnReviewState: {
    id: 'testStudio.testSetDetail.columnReviewState',
    defaultMessage: 'Review state',
    description: "Column header of a test set's Documents table: where the document stands in the review of its labels. Tight.",
  },
  columnSize: {
    id: 'testStudio.testSetDetail.columnSize',
    defaultMessage: 'Size',
    description: "Column header of a test set's Documents table: the file size. Tight.",
  },
  columnLastModified: {
    id: 'testStudio.testSetDetail.columnLastModified',
    defaultMessage: 'Last modified',
    description: "Column header of a test set's Documents table: when the file last changed. Tight.",
  },
  columnGtSections: {
    id: 'testStudio.testSetDetail.columnGtSections',
    defaultMessage: 'GT sections',
    description: "Column header of a test set's Documents table: how many sections the document's ground truth (GT) has. Tight.",
  },
  edit: {
    id: 'testStudio.testSetDetail.edit',
    defaultMessage: 'Edit',
    description: "Link in the last column of a test set's Documents table: opens the document's ground truth for editing. Short.",
  },
  selectionGroup: {
    id: 'testStudio.testSetDetail.selectionGroup',
    defaultMessage: 'Document selection',
    description: "Accessible name of the selection controls of a test set's Documents table.",
  },
  selectAllOnPage: {
    id: 'testStudio.testSetDetail.selectAllOnPage',
    defaultMessage: 'Select all documents on this page',
    description: "Accessible name of the select-all checkbox of a test set's Documents table.",
  },
  selectDocument: {
    id: 'testStudio.testSetDetail.selectDocument',
    defaultMessage: 'Select {name}',
    description: "Accessible name of a row checkbox of a test set's Documents table. {name} is the document's name.",
  },
  loadingDocuments: {
    id: 'testStudio.testSetDetail.loadingDocuments',
    defaultMessage: 'Loading documents',
    description: "Shown in a test set's Documents table while its documents load.",
  },
  findDocuments: {
    id: 'testStudio.testSetDetail.findDocuments',
    defaultMessage: 'Find documents in this set',
    description: "Placeholder and accessible name of the search box of a test set's Documents table; the search covers the whole set.",
  },
  noDocuments: {
    id: 'testStudio.testSetDetail.noDocuments',
    defaultMessage: 'No documents',
    description: "Title of the empty state of a test set's Documents table.",
  },
  noMatch: {
    id: 'testStudio.testSetDetail.noMatch',
    defaultMessage: 'No document in this test set matches "{search}".',
    description: "Empty state of a test set's Documents table under a search. {search} is the text searched for.",
  },
  emptySet: {
    id: 'testStudio.testSetDetail.emptySet',
    defaultMessage:
      'This test set has no documents. Use Add documents to bring some in: processed documents, files in a bucket, a zip upload, or generated documents.',
    description: 'Empty state of a test set\'s Documents table when the set is empty. "Add documents" is the menu button above the table.',
  },
  clearDraftsHeader: {
    id: 'testStudio.testSetDetail.clearDraftsHeader',
    defaultMessage: 'Clear draft labels',
    description: 'Header of the dialog that deletes the machine-drafted labels of a test set.',
  },
  cancel: {
    id: 'testStudio.testSetDetail.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the Clear draft labels dialog: closes it without deleting anything. Short.',
  },
  deleteDraftLabels: {
    id: 'testStudio.testSetDetail.deleteDraftLabels',
    defaultMessage: 'Delete draft labels',
    description: 'Confirm button of the Clear draft labels dialog. Short.',
  },
  clearDraftsBody: {
    id: 'testStudio.testSetDetail.clearDraftsBody',
    defaultMessage:
      'Deletes every machine-generated draft label in this test set, leaving the documents in place so you can re-label them with a different configuration.',
    description: 'Body of the Clear draft labels dialog: what the confirm button does.',
  },
  clearDraftsKept: {
    id: 'testStudio.testSetDetail.clearDraftsKept',
    defaultMessage:
      'Reviewed labels, and any ground truth you uploaded or generated, are kept. Only labels tagged <b>Draft (machine)</b> are removed.',
    description:
      'Note in the Clear draft labels dialog. "Draft (machine)" in <b> is the name of the label badge of machine-drafted labels; use the same words as that badge.',
  },
  advanced: {
    id: 'testStudio.testSetDetail.advanced',
    defaultMessage: 'Advanced',
    description: 'Header of the collapsed section of the Clear draft labels dialog that holds the reset of every label. Short.',
  },
  resetHeader: {
    id: 'testStudio.testSetDetail.resetHeader',
    defaultMessage: 'Reset all labels, including reviewed ones',
    description: 'Header of the warning in the Advanced section of the Clear draft labels dialog.',
  },
  resetBody: {
    id: 'testStudio.testSetDetail.resetBody',
    defaultMessage:
      'This deletes <b>every</b> label in this test set — reviewed and confirmed annotations, uploaded ground truth, the review history, and the calibration measurements collected from past reviews. The documents themselves are kept. The test set returns to <b>Unlabeled</b>, as if it had just been created.',
    description:
      'Warning in the Advanced section of the Clear draft labels dialog: what resetting all labels deletes. "Unlabeled" in <b> is the name of the label state of a set with no labels.',
  },
  resetNoUndo: {
    id: 'testStudio.testSetDetail.resetNoUndo',
    defaultMessage: 'There is no undo. Annotation work discarded here cannot be recovered.',
    description: 'Last paragraph of the reset warning in the Clear draft labels dialog.',
  },
  resetConfirmLabel: {
    id: 'testStudio.testSetDetail.resetConfirmLabel',
    defaultMessage: 'To confirm, type <b>{testSetId}</b>',
    description: "Label of the field where an administrator types the test set's name, {testSetId}, to enable Reset all labels.",
  },
  resetAllLabels: {
    id: 'testStudio.testSetDetail.resetAllLabels',
    defaultMessage: 'Reset all labels',
    description: 'Button in the Advanced section of the Clear draft labels dialog: deletes every label of the test set. Short.',
  },
});

const bold = (chunks: React.ReactNode[]): React.JSX.Element => <b>{chunks}</b>;

/** Display names of the label-quality tiers the estimator emits; any other tier is shown capitalised, as it was stored. */
const TIER_MESSAGES: Record<string, (typeof messages)['tierGold']> = {
  gold: messages.tierGold,
  silver: messages.tierSilver,
  bronze: messages.tierBronze,
  unrated: messages.tierUnrated,
};

const TierName = ({ tier }: { tier: string }): React.JSX.Element => {
  const known = Object.prototype.hasOwnProperty.call(TIER_MESSAGES, tier) ? TIER_MESSAGES[tier] : undefined;
  return known ? <FormattedMessage {...known} /> : <>{tier.charAt(0).toUpperCase() + tier.slice(1)}</>;
};

const PAGE_SIZE = 50;

/**
 * How long the search box waits before asking the server. The search covers the
 * whole set rather than the page on screen, so it is a LIST over the set's keys —
 * cheap, but not cheap enough to run once per keystroke.
 */
const SEARCH_DEBOUNCE_MS = 300;

/**
 * After a bucket or zip add, how often the set's size is re-read and for how long.
 * The copier and extractor report only through the set's status, which this page
 * does not hold, so the size is the signal that documents have landed.
 */
const ARRIVAL_POLL_MS = 5000;
const ARRIVAL_WATCH_MS = 2 * 60 * 1000;
/** Generation runs for minutes and reports through its job, so that is polled instead. */
const GENERATION_POLL_MS = 5000;

export interface TestSetDocumentItem {
  objectKey: string;
  inputKey: string;
  size?: number | null;
  lastModified?: string | null;
  sections: TestSetDocumentSectionRef[];
  labelSource?: string | null;
  minConfidence?: number | null;
  confidenceThreshold?: number | null;
  alertCount?: number | null;
  fieldCount?: number | null;
}

export const renderLabelSource = (labelSource?: string | null): React.JSX.Element => {
  if (!labelSource)
    return (
      <Badge color="severity-neutral">
        <FormattedMessage {...messages.unlabeledBadge} />
      </Badge>
    );
  const badge = LABEL_SOURCE_BADGES[labelSource];
  return badge ? (
    <Badge color={badge.color}>
      <FormattedMessage {...badge.label} />
    </Badge>
  ) : (
    <Badge color="grey">{labelSource}</Badge>
  );
};

/**
 * Confidence as a percentage, colored against the configured alert threshold: red
 * below it, amber within 10 points above it, otherwise plain. Fixed bands would
 * contradict the assessment config, where whether 0.85 passes depends on the
 * threshold. The 80% default applies only when the result carries no threshold.
 */
const DEFAULT_CONFIDENCE_THRESHOLD_PCT = 80;
const NEAR_THRESHOLD_MARGIN_PCT = 10;

export const renderConfidence = (
  value: number | null | undefined,
  threshold: number | null | undefined,
  locale: Locale,
): React.JSX.Element | string => {
  if (value === null || value === undefined) return '-';
  const pct = value <= 1 ? value * 100 : value;
  const rawThreshold = threshold ?? null;
  const thresholdPct = rawThreshold === null ? DEFAULT_CONFIDENCE_THRESHOLD_PCT : rawThreshold <= 1 ? rawThreshold * 100 : rawThreshold;
  const below = pct < thresholdPct;
  const near = !below && pct < thresholdPct + NEAR_THRESHOLD_MARGIN_PCT;
  const color = below ? 'text-status-error' : near ? 'text-status-warning' : 'text-status-success';
  return (
    <Box color={color} fontWeight={below ? 'bold' : 'normal'}>
      {formatPercent(pct / 100, locale, { fractionDigits: 1 })}
    </Box>
  );
};

/**
 * A test set's label quality, led by the estimated accuracy. The number is the
 * primary signal and the tier is shorthand for it: a bare "Gold" badge reads as a
 * certification claim, so the percentage is always shown alongside.
 *
 * No tier uses bare `grey`, which renders near-black in Cloudscape and makes the
 * weakest tier look like the emphatic one.
 */
export const QUALITY_TIER_COLORS: Record<string, 'green' | 'blue' | 'severity-neutral' | 'red'> = {
  gold: 'green',
  silver: 'blue',
  bronze: 'severity-neutral',
  // NOT red. "Unrated" is the absence of a defensible claim, not a fault — and
  // reviewing a document can legitimately move a set INTO it: once there is
  // enough evidence to test whether confidence ranks correctness, the estimator
  // may find it does not, and withdraw the number it had been inferring from a
  // cross-set prior. Red made that read as "your review broke this set", when in
  // fact the preceding Bronze figure was the less honest of the two states.
  unrated: 'severity-neutral',
};

/** The legend's trigger text, the label-accuracy column's header: the Test Sets table sizes the column from it. */
export const labelAccuracyLegendTrigger = messages.legendTrigger;

/**
 * What the four tiers mean, all of them at once.
 *
 * The per-row popover explains only the tier that row happens to have, so a set
 * badged "Bronze" told you Bronze was bad without telling you what better looked
 * like or how to get there. Mirrors TIER_EXPLANATIONS in
 * `idp_common/evaluation/confidence_curve.py` — if the thresholds move there,
 * they move here.
 */
export const LabelAccuracyLegend = (): React.JSX.Element => {
  const intl = useIntl();
  return (
    <Popover
      dismissButton={false}
      position="bottom"
      size="large"
      triggerType="custom"
      header={intl.formatMessage(messages.legendHeader)}
      content={
        <SpaceBetween size="xs">
          <Box variant="span" fontSize="body-s">
            <FormattedMessage {...messages.legendIntro} />
          </Box>
          <Box variant="span" fontSize="body-s">
            <FormattedMessage
              {...messages.legendGold}
              values={{
                tier: (
                  <Badge color="green">
                    <FormattedMessage {...messages.tierGold} />
                  </Badge>
                ),
              }}
            />
          </Box>
          <Box variant="span" fontSize="body-s">
            <FormattedMessage
              {...messages.legendSilver}
              values={{
                tier: (
                  <Badge color="blue">
                    <FormattedMessage {...messages.tierSilver} />
                  </Badge>
                ),
              }}
            />
          </Box>
          <Box variant="span" fontSize="body-s">
            <FormattedMessage
              {...messages.legendBronze}
              values={{
                tier: (
                  <Badge color="severity-neutral">
                    <FormattedMessage {...messages.tierBronze} />
                  </Badge>
                ),
              }}
            />
          </Box>
          <Box variant="span" fontSize="body-s">
            <FormattedMessage
              {...messages.legendUnrated}
              values={{
                tier: (
                  <Badge color="severity-neutral">
                    <FormattedMessage {...messages.tierUnrated} />
                  </Badge>
                ),
              }}
            />
          </Box>
          <Box variant="span" fontSize="body-s" color="text-body-secondary">
            <FormattedMessage {...messages.legendAuthored} />
          </Box>
        </SpaceBetween>
      }
    >
      <Box variant="span" fontSize="body-s" color="text-status-info">
        <FormattedMessage {...messages.legendTrigger} /> <Icon name="status-info" size="small" />
      </Box>
    </Popover>
  );
};

/**
 * The accuracy cell, including the cases where there is no estimate to show.
 *
 * Separate from `renderQualityTier` because the honest answer depends on WHY the
 * estimate is missing, and only the caller knows: a machine-drafted set with no
 * curve yet is genuinely unassessed, whereas a set of human ground truth has
 * nothing to assess. Rendering both as "-" inverted the trust signal — the
 * authored set, which is the reference, looked worse than the draft that was
 * being measured against it.
 */
export const renderLabelAccuracy = (
  entry?: { tier?: string | null; reason?: string | null; accuracy?: number | null } | null,
  labelState?: string | null,
  isEstimating?: boolean,
): React.JSX.Element => {
  if (entry?.tier) return renderQualityTier(entry.tier, entry.reason, entry.accuracy);

  // Estimates arrive one request per set, after the table has already rendered.
  // Without this the column asserted a verdict for the second or two the calls
  // were in flight, then replaced it with a percentage — caught on a live stack,
  // where a 2000-document set flashed "Ground truth" before settling on
  // "76.1% est. Bronze".
  if (isEstimating)
    return (
      <StatusIndicator type="loading">
        <FormattedMessage {...messages.estimating} />
      </StatusIndicator>
    );

  if (labelState === 'labeled') {
    return (
      <Popover
        dismissButton={false}
        position="top"
        size="medium"
        triggerType="custom"
        content={
          <Box variant="span" fontSize="body-s">
            <FormattedMessage {...messages.noEstimateForGroundTruth} />
          </Box>
        }
      >
        <Badge color="green">
          <FormattedMessage {...messages.accuracyGroundTruth} />
        </Badge>
      </Popover>
    );
  }

  return (
    <Box color="text-status-inactive">
      <FormattedMessage {...messages.notAssessed} />
    </Box>
  );
};

/**
 * The "98.2% est." figure of a rated tier. `renderQualityTier` and `renderLabelAccuracy` are
 * plain functions that the Test Sets list and their tests call directly, so they cannot read
 * the UI locale themselves; this component does, where the figure is rendered.
 */
const EstimatedAccuracy = ({ accuracy, decimals }: { accuracy: number; decimals: number }): React.JSX.Element => {
  const { locale } = useFormatters();
  return (
    <Box variant="span">
      <FormattedMessage
        {...messages.estimatedAccuracy}
        values={{ accuracy: formatPercent(accuracy, locale, { fractionDigits: decimals }) }}
      />
    </Box>
  );
};

export const renderQualityTier = (
  tier?: string | null,
  reason?: string | null,
  accuracy?: number | null,
  /* Callers that know the estimate is unmeasured pass 0, so the tier's number does
     not contradict a headline rounded for the same reason. Defaults to the existing
     precision, leaving every current caller unchanged. */
  decimals = 1,
): React.JSX.Element => {
  if (!tier) return <Box color="text-status-inactive">-</Box>;
  const label = <TierName tier={tier} />;
  const detail = (
    <SpaceBetween size="xxs">
      <Box variant="span" fontWeight="bold">
        {label}
      </Box>
      <Box variant="span">{reason || ''}</Box>
    </SpaceBetween>
  );
  // Unrated: one compact, clickable verdict. The reason is the whole content of
  // that verdict and used to be printed inline beside a redundant "Unrated" badge,
  // which made a status cell four lines tall on every unrated row of the Test Sets
  // table. The dotted text trigger says there is more; one click shows it.
  if (tier === 'unrated') {
    return (
      <Popover dismissButton={false} position="top" size="medium" triggerType="text" content={detail}>
        <Box variant="span" color="text-body-secondary">
          <FormattedMessage {...messages.notRated} />
        </Box>
      </Popover>
    );
  }
  return (
    <Popover dismissButton={false} position="top" size="medium" triggerType="custom" content={detail}>
      <SpaceBetween direction="horizontal" size="xxs" alignItems="center">
        {accuracy !== null && accuracy !== undefined ? (
          <EstimatedAccuracy accuracy={accuracy} decimals={decimals} />
        ) : (
          <Box variant="span" color="text-body-secondary">
            <FormattedMessage {...messages.notRated} />
          </Box>
        )}
        <Badge color={QUALITY_TIER_COLORS[tier] ?? 'severity-neutral'}>{label}</Badge>
      </SpaceBetween>
    </Popover>
  );
};

/**
 * How many fields need a human, as a count rather than a score — the same signal
 * human review uses in the Document List, and a direct measure of the work. The
 * lowest score stays in the popover because the calibration curve is built on it.
 */
export const renderAlertCount = (
  alertCount: number | null | undefined,
  fieldCount: number | null | undefined,
  minConfidence: number | null | undefined,
  threshold: number | null | undefined,
  locale: Locale,
): React.JSX.Element | string => {
  if (alertCount === null || alertCount === undefined) return '-';
  const detail = (
    <SpaceBetween size="xxs">
      <Box variant="span">
        <FormattedMessage
          {...messages.lowestConfidence}
          values={{
            confidence: minConfidence === null || minConfidence === undefined ? '-' : renderConfidence(minConfidence, threshold, locale),
          }}
        />
      </Box>
      <Box variant="span" fontSize="body-s" color="text-body-secondary">
        {threshold === null || threshold === undefined ? (
          <FormattedMessage {...messages.alertsDefaultThreshold} />
        ) : (
          <FormattedMessage
            {...messages.alertsConfiguredThreshold}
            values={{ threshold: formatPercent(threshold <= 1 ? threshold : threshold / 100, locale, { fractionDigits: 0 }) }}
          />
        )}
      </Box>
    </SpaceBetween>
  );
  return (
    <Popover dismissButton={false} position="top" size="medium" triggerType="custom" content={detail}>
      <Box color={alertCount > 0 ? 'text-status-error' : 'text-status-success'} fontWeight={alertCount > 0 ? 'bold' : 'normal'}>
        {alertCount === 0 ? (
          <FormattedMessage {...messages.noneFlagged} values={{ fields: fieldCount ?? 0 }} />
        ) : (
          <FormattedMessage {...messages.someFlagged} values={{ alerts: alertCount, fields: fieldCount ?? 0 }} />
        )}
      </Box>
    </Popover>
  );
};

/**
 * Where this document stands in the review loop, as distinct from the model's
 * confidence, which review never changes.
 */
export const renderReviewState = (labelSource?: string | null): React.JSX.Element => {
  if (labelSource === 'reviewed-human') {
    return (
      <StatusIndicator type="success">
        <FormattedMessage {...messages.reviewed} />
      </StatusIndicator>
    );
  }
  if (labelSource === 'draft-machine') {
    return (
      <StatusIndicator type="pending">
        <FormattedMessage {...messages.awaitingReview} />
      </StatusIndicator>
    );
  }
  if (!labelSource) {
    return (
      <StatusIndicator type="info">
        <FormattedMessage {...messages.reviewStateUnlabeled} />
      </StatusIndicator>
    );
  }
  // Uploaded or generated ground truth: authored, so there is nothing to review.
  return (
    <StatusIndicator type="success">
      <FormattedMessage {...messages.reviewStateGroundTruth} />
    </StatusIndicator>
  );
};

export const formatSize = (size: number | null | undefined, locale: Locale, intl: IntlShape): string => {
  if (size === null || size === undefined) return '-';
  if (size < 1024) return intl.formatMessage(messages.sizeBytes, { size });
  if (size < 1024 * 1024) return intl.formatMessage(messages.sizeKilobytes, { size: formatFixed(size / 1024, locale, 1) });
  return intl.formatMessage(messages.sizeMegabytes, { size: formatFixed(size / (1024 * 1024), locale, 1) });
};

// Comparators for the sortable document columns.
//
// Stable on purpose: Cloudscape decides which header carries the sorted chevron by
// comparing the comparator (or the sorting field) it was handed back with the ones on
// the current column definitions. The definitions here are written inline in the
// table, so an inline comparator is a new function on every render — the rows would
// stay sorted while the chevron fell back to "sortable", i.e. the same complaint this
// fixes, one click later. So each is module-level, or, for the Document column, made
// once per page with `useMemo`.
//
// Comparators rather than `sortingField` for the same identity reason in reverse:
// "Extraction labels" and "Review state" are two renderings of `labelSource`, so a
// shared `sortingField` marks both headers as sorted at once, and neither can order by
// what its own column shows.

/**
 * Documents by name, collated for the locale `locale()` returns (`intl.locale`) when they are
 * compared, rather than the browser's language. A getter rather than a value so that one
 * comparator serves every language: the Document column has no `sortingField`, so the table knows
 * it is the sorted column only while its comparator is the same function, and the sorting state
 * keeps the comparator from the click, so a language switch must neither replace it nor leave it
 * collating for the previous language.
 */
export const compareByObjectKey = (locale: () => string): ((a: TestSetDocumentItem, b: TestSetDocumentItem) => number) => {
  let collatorLocale = '';
  let collator = new Intl.Collator('en');
  return (a, b) => {
    const wanted = locale();
    if (wanted !== collatorLocale) {
      collator = new Intl.Collator(wanted);
      collatorLocale = wanted;
    }
    return collator.compare(a.objectKey, b.objectKey);
  };
};

export const compareByLabelSource = (a: TestSetDocumentItem, b: TestSetDocumentItem): number =>
  (a.labelSource ?? '').localeCompare(b.labelSource ?? '');

/** Documents carrying no alert count sort below zero alerts, not alongside them. */
export const compareByAlertCount = (a: TestSetDocumentItem, b: TestSetDocumentItem): number => (a.alertCount ?? -1) - (b.alertCount ?? -1);

/**
 * Review progress, so ascending puts the documents needing work first. Ordered
 * by the states `renderReviewState` renders, not alphabetically by the raw
 * `labelSource` — "Awaiting review" after "Ground truth" is noise in the one
 * column a reviewer sorts to find their queue.
 */
const REVIEW_STATE_RANK: Record<string, number> = {
  '': 0,
  'draft-machine': 1,
  'reviewed-human': 2,
};
const reviewStateRank = (labelSource?: string | null): number => REVIEW_STATE_RANK[labelSource ?? ''] ?? 3;

export const compareByReviewState = (a: TestSetDocumentItem, b: TestSetDocumentItem): number =>
  reviewStateRank(a.labelSource) - reviewStateRank(b.labelSource);

const TestSetDetail = (): React.JSX.Element => {
  const { testSetId } = useParams<{ testSetId: string }>();
  const navigate = useNavigate();
  const { navigationOpen, setNavigationOpen } = useAppContext();
  const appLayoutLabels = useAppLayoutLabels();
  const { settings } = useSettingsContext();
  const { formatDateTime, locale } = useFormatters();
  // One comparator for the page's life, reading the current language (see compareByObjectKey).
  const localeRef = useRef(locale);
  localeRef.current = locale;
  const byObjectKey = useMemo(() => compareByObjectKey(() => localeRef.current), []);
  const testSetBucket = (settings as Record<string, unknown>).TestSetBucket as string | undefined;

  const [documents, setDocuments] = useState<TestSetDocumentItem[]>([]);
  // Server pagination: pageTokens[i] is the nextToken that fetches page i+1.
  const [pageTokens, setPageTokens] = useState<(string | null)[]>([null]);
  const [currentPageIndex, setCurrentPageIndex] = useState(1);
  const [hasMore, setHasMore] = useState(false);
  // The set's size, from the server. The page length is not the total.
  const [totalCount, setTotalCount] = useState<number | null>(null);
  /** The set's own status, carried on the documents page. `null` until it is read. */
  const [setStatus, setSetStatus] = useState<string | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  /**
   * Page notices and errors are held as rendered messages, worded when they render, so a
   * notice set by a poll or a fetch created earlier follows the current language. Server text
   * stays as the server sent it.
   */
  const [error, setError] = useState<React.ReactNode>(null);
  /**
   * The server refused the token for the page asked for (BAD_CURSOR: tokens are
   * sealed, bound to the caller and this listing, and expire after an hour). The
   * documents already shown stay, paging is off, and the list can be loaded again
   * from its first page.
   */
  const [tokenRefused, setTokenRefused] = useState(false);
  /** What is in the search box. */
  const [filterText, setFilterText] = useState('');
  /**
   * The search the server is answering, which lags `filterText` by the debounce.
   * Held separately so the table's copy can distinguish "no search" from "a
   * search that matched nothing" without reacting to a half-typed word.
   */
  const [searchText, setSearchText] = useState('');
  /** Documents in the whole set matching `searchText`; `null` when none is active. */
  const [matchCount, setMatchCount] = useState<number | null>(null);
  /** The search stopped before the end of the set, so `matchCount` is a lower bound. */
  const [searchTruncated, setSearchTruncated] = useState(false);
  const [labelJob, setLabelJob] = useState<{
    jobId: string;
    status: string;
    total: number;
    labeled: number;
    skippedAlreadyLabeled?: number | null;
  } | null>(null);
  const [isStartingLabels, setIsStartingLabels] = useState(false);
  const [showEffortModal, setShowEffortModal] = useState(false);
  const [showLabelModal, setShowLabelModal] = useState(false);
  // `canWrite` is Admin-or-Author, the two groups `publishTestSetVersion` is
  // declared for in scripts/api_rbac_expectations.yaml. The server is the
  // authority; this only stops offering a control that would come back 403.
  const { isAdmin, canWrite } = useUserRole();
  const intl = useIntl();
  const [showPublishModal, setShowPublishModal] = useState(false);
  const [isPublishing, setIsPublishing] = useState(false);
  /**
   * A publish failure, shown inside the dialog rather than on the page. The dialog stays
   * open so a retry keeps the user's inputs, and an error behind a modal reaches nobody.
   */
  const [publishError, setPublishError] = useState<string | null>(null);
  const [publishedMessage, setPublishedMessage] = useState<React.ReactNode>(null);
  /**
   * Highest version this set has published, for the publish dialog. Read when the
   * dialog opens rather than on page load, and `null` until then.
   */
  const [latestVersion, setLatestVersion] = useState<number | null>(null);
  const [showClearDraftsModal, setShowClearDraftsModal] = useState(false);
  const [resetConfirmText, setResetConfirmText] = useState('');
  const [isResetting, setIsResetting] = useState(false);
  const [isClearingDrafts, setIsClearingDrafts] = useState(false);
  const [clearedMessage, setClearedMessage] = useState<React.ReactNode>(null);
  const [worstFirst, setWorstFirst] = useState(true);
  /**
   * The column the user sorted by, or `null` for the default order. Held here
   * rather than taken from `useCollection` because the "worst-first" button is a
   * second ordering of the same rows: the two have to be able to clear each
   * other, and a collection's sorting state cannot be cleared once set.
   */
  const [sorting, setSorting] = useState<{ column: TableProps.SortingColumn<TestSetDocumentItem>; isDescending: boolean } | null>(null);
  const [selectedItems, setSelectedItems] = useState<TestSetDocumentItem[]>([]);
  const [showRemoveModal, setShowRemoveModal] = useState(false);
  const [isRemoving, setIsRemoving] = useState(false);
  const [removedMessage, setRemovedMessage] = useState<React.ReactNode>(null);
  const [addDocsMode, setAddDocsMode] = useState<AddDocumentsMode | null>(null);
  const [showGenerateModal, setShowGenerateModal] = useState(false);
  /** Progress of an add in flight, from any of the three sources. */
  const [arrivalNotice, setArrivalNotice] = useState<{ type: 'info' | 'success' | 'error'; text: React.ReactNode } | null>(null);
  const arrivalTimer = useRef<ReturnType<typeof setInterval> | null>(null);
  /**
   * Lets only the newest document fetch render its reply. The search box issues a
   * request per settled keystroke and the replies do not arrive in order; the
   * reasoning and the measurements are in `latestResponseOnly.ts`.
   *
   * `useMemo` rather than `useRef(createLatestResponseGuard())`: the latter calls
   * the factory on every render and throws away every result but the first, which
   * reads as if a fresh guard were wanted each time. One guard per mounted table is
   * what is meant — two tables must not cancel each other's requests.
   */
  const responseGuard = useMemo(createLatestResponseGuard, []);
  const { available: generatorAvailable, getJobStatus } = useSyntheticDataGenerator();

  const fetchPage = useCallback(
    async (pageIndex: number, tokens: (string | null)[]) => {
      if (!testSetId) return;
      // Claim this fetch as the current one. Anything that comes back after a
      // later fetch has started is discarded below rather than rendered.
      const isCurrentFetch = responseGuard.claim();
      setIsLoading(true);
      setError(null);
      // Rows may be gone or renumbered after any refetch, so a selection made
      // against the old page must not survive it.
      setSelectedItems([]);
      try {
        const response = await client.graphql({
          query: getTestSetDocuments,
          variables: {
            testSetId,
            limit: PAGE_SIZE,
            nextToken: tokens[pageIndex - 1] ?? undefined,
            // Searching is the server's job because the set is paginated there:
            // filtering the 50 rows held here would answer about the page while
            // looking like it answered about the set.
            search: searchText || undefined,
          },
        });
        // A superseded reply is thrown away. Without this the rows are whichever
        // reply lands last, and the ordering is actively against us: the search
        // box issues one request per settled keystroke, and a broad search is
        // SLOWER than a narrow one, because every document it returns is hydrated
        // with a read per section. So "0" (500 matches, 50 rows to hydrate)
        // routinely lands after "0063" (1 match) and replaces the one match with
        // page 1 of almost the whole set — the search looking like it reset
        // itself a moment after working.
        if (!isCurrentFetch()) return;
        const page = response.data?.getTestSetDocuments;
        setDocuments((page?.documents ?? []) as TestSetDocumentItem[]);
        setHasMore(Boolean(page?.nextToken));
        setTotalCount(page?.totalCount ?? null);
        setSetStatus(page?.status ?? null);
        setMatchCount(page?.matchCount ?? null);
        setSearchTruncated(Boolean(page?.searchTruncated));
        setTokenRefused(false);
        setPageTokens((prev) => {
          const next = [...prev];
          next[pageIndex] = page?.nextToken ?? null;
          return next;
        });
        // Resume polling a job this session did not start: harvesting happens on
        // read, so an unpolled job stays RUNNING forever.
        if (page?.activeLabelJobId) {
          setLabelJob((current) =>
            current?.jobId === page.activeLabelJobId
              ? current
              : { jobId: page.activeLabelJobId as string, status: 'RUNNING', total: 0, labeled: 0 },
          );
        }
      } catch (err) {
        logger.error('Error loading test set documents:', err);
        // Same reasoning as the success path: a superseded request's failure must
        // not put an error banner over a later request that worked.
        if (isCurrentFetch()) {
          if (tokens[pageIndex - 1] && isRefusedPageToken(err)) {
            // Every token held was issued with or before the refused one, so none
            // is kept; the list restarts from its first page when asked.
            setTokenRefused(true);
            setHasMore(false);
            setPageTokens([null]);
            // Page 1 is the only page the remaining token (none) can reach, so a
            // refetch from elsewhere (a finished draft-label job) loads page 1 under
            // page 1's index rather than writing its token under the refused page's.
            setCurrentPageIndex(1);
          } else {
            setError(<FormattedMessage {...messages.loadFailed} />);
          }
        }
      } finally {
        // Only the current request owns the spinner. An earlier one clearing it
        // would report "loaded" while the request whose rows will actually be
        // shown is still in flight.
        if (isCurrentFetch()) setIsLoading(false);
      }
    },
    [testSetId, searchText],
  );

  /**
   * The latest `fetchPage`, for the two arrival/generation polls below.
   *
   * Those create a `setInterval` once and their callback would otherwise keep
   * calling the `fetchPage` that existed when the interval started — which closes
   * over the search in force at *that* moment. A search typed while an add or a
   * generation is in flight was therefore thrown away by the next poll, which
   * refetched unfiltered: the same symptom as a lost search, reached by a
   * different route. Click handlers are rebuilt every render and so are fine.
   */
  const fetchPageRef = useRef(fetchPage);
  useEffect(() => {
    fetchPageRef.current = fetchPage;
  }, [fetchPage]);

  /**
   * Let the search box settle before asking the server, so a typed word is one
   * scan of the set rather than one per keystroke.
   */
  useEffect(() => {
    const timer = setTimeout(() => setSearchText(filterText.trim()), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [filterText]);

  /**
   * Loads page 1, and reloads it whenever the search changes — `fetchPage` closes
   * over `searchText`, so a new search gives this effect a new identity. Page 1 is
   * the only page a new search can land on: the tokens held are offsets into the
   * previous search's matches, which say nothing about this one's.
   *
   * The match count and the truncation flag are dropped here rather than left to
   * be replaced when the reply lands. They describe the *previous* needle, and the
   * reply is a debounce plus a round trip away — so leaving them would caption the
   * table "(50 of 73 matching)" while the search that produced 73 is no longer the
   * one in the box. That is the same statement-about-stale-data this page is being
   * fixed for, one layer up.
   */
  useEffect(() => {
    setPageTokens([null]);
    setCurrentPageIndex(1);
    setMatchCount(null);
    setSearchTruncated(false);
    fetchPage(1, [null]);
  }, [testSetId, fetchPage]);

  const handlePageChange = (pageIndex: number) => {
    setCurrentPageIndex(pageIndex);
    fetchPage(pageIndex, pageTokens);
  };

  /** Load the list again from its first page, after a refused page token. */
  const restartFromFirstPage = () => {
    setTokenRefused(false);
    setPageTokens([null]);
    setCurrentPageIndex(1);
    fetchPage(1, [null]);
  };

  const stopArrivalWatch = () => {
    if (arrivalTimer.current) {
      clearInterval(arrivalTimer.current);
      arrivalTimer.current = null;
    }
  };
  useEffect(() => stopArrivalWatch, []);

  /** After a bucket or zip add: re-read the set's size until it moves, then refetch. */
  const watchForArrival = (message: React.ReactNode) => {
    stopArrivalWatch();
    setRemovedMessage(null);
    const sizeBefore = totalCount;
    const startedAt = Date.now();
    setArrivalNotice({ type: 'info', text: message });
    arrivalTimer.current = setInterval(async () => {
      if (Date.now() - startedAt > ARRIVAL_WATCH_MS) {
        stopArrivalWatch();
        setArrivalNotice({ type: 'info', text: <FormattedMessage {...messages.stillAdding} /> });
        return;
      }
      try {
        const response = await client.graphql({
          query: getTestSetDocuments,
          variables: { testSetId: testSetId ?? '', limit: 1 },
        });
        const size = response.data?.getTestSetDocuments?.totalCount ?? null;
        if (size !== null && size !== sizeBefore) {
          stopArrivalWatch();
          setArrivalNotice({ type: 'success', text: <FormattedMessage {...messages.documentsArriving} values={{ count: size }} /> });
          setCurrentPageIndex(1);
          fetchPageRef.current(1, [null]);
        }
      } catch (err) {
        logger.debug('Arrival poll failed; will retry:', err);
      }
    }, ARRIVAL_POLL_MS);
  };

  /** After starting generation into this set: follow the job, then refetch. */
  const watchGeneration = (jobId: string) => {
    stopArrivalWatch();
    setRemovedMessage(null);
    setArrivalNotice({ type: 'info', text: <FormattedMessage {...messages.generatingInto} /> });
    arrivalTimer.current = setInterval(async () => {
      const job = await getJobStatus(jobId);
      if (!job) return;
      if (job.status === 'COMPLETED') {
        stopArrivalWatch();
        setArrivalNotice({ type: 'success', text: <FormattedMessage {...messages.generationComplete} /> });
        setCurrentPageIndex(1);
        fetchPageRef.current(1, [null]);
      } else if (job.status === 'FAILED') {
        stopArrivalWatch();
        setArrivalNotice({
          type: 'error',
          text: (
            <FormattedMessage
              {...messages.generationFailed}
              values={{
                error: job.errorMessage ? (
                  extractGraphQLErrorMessage(job.errorMessage, intl)
                ) : (
                  <FormattedMessage {...messages.unknownError} />
                ),
              }}
            />
          ),
        });
      } else if (job.statusMessage) {
        setArrivalNotice({
          type: 'info',
          text: <FormattedMessage {...messages.generationProgress} values={{ status: job.statusMessage }} />,
        });
      }
    }, GENERATION_POLL_MS);
  };

  const handleRemoveDocuments = async () => {
    if (!testSetId || selectedItems.length === 0) return;
    setIsRemoving(true);
    setError(null);
    // An arrival notice from an earlier add would otherwise sit beside the
    // removal message, still announcing the documents that were just removed.
    stopArrivalWatch();
    setArrivalNotice(null);
    try {
      const response = await client.graphql({
        query: removeDocumentsFromTestSet,
        // objectKey is the name relative to input/, which is what the mutation
        // deletes under; inputKey is the full object key.
        variables: { testSetId, fileNames: selectedItems.map((d) => d.objectKey) },
      });
      setShowRemoveModal(false);
      setRemovedMessage(
        response.data?.removeDocumentsFromTestSet?.lastAddResult ?? (
          <FormattedMessage {...messages.removed} values={{ count: selectedItems.length }} />
        ),
      );
      setCurrentPageIndex(1);
      fetchPage(1, [null]);
    } catch (err) {
      logger.error('Error removing documents:', err);
      setShowRemoveModal(false);
      setError(<FormattedMessage {...messages.removeFailed} values={{ error: getErrorMessage(err, intl) }} />);
    } finally {
      setIsRemoving(false);
    }
  };

  /**
   * Open the publish dialog, and read the set's existing versions so it can name the
   * number it is about to create.
   *
   * Read here rather than on page load because `getTestSetVersions` is Admin-or-Author
   * while this page is also reachable by an Annotator, and because nobody who never
   * opens the dialog needs it. A failure is logged and leaves the number unknown with
   * the dialog still usable — the server assigns the real number either way.
   */
  const openPublishDialog = async () => {
    setError(null);
    setPublishedMessage(null);
    setLatestVersion(null);
    setShowPublishModal(true);
    try {
      const response = await client.graphql({
        query: getTestSetVersions,
        variables: { testSetId: testSetId ?? '' },
      });
      const numbers = (response.data?.getTestSetVersions ?? []).map((v) => v?.version ?? 0);
      setLatestVersion(numbers.length > 0 ? Math.max(...numbers) : 0);
    } catch (err) {
      logger.error('Error loading test set versions:', err);
    }
  };

  /**
   * Identifies one publish *attempt*, across however many tries it takes.
   *
   * Publishing copies the set's labels, and the dispatcher gives up at 20s while the
   * resolver runs on — so an error here does not mean nothing happened. Retrying under the
   * same token replays the version the first try created, or is told that try is still
   * running, instead of making a second version and a second full copy. Retired on success
   * and on dismissal, so a deliberate second publish is a new attempt.
   */
  const publishAttemptToken = useRef<string | null>(null);

  const dismissPublishDialog = () => {
    // Closing the dialog abandons the attempt, so the token goes with it. Keeping it would
    // make the next, deliberate publish replay this one's version instead of creating a new
    // version.
    publishAttemptToken.current = null;
    setPublishError(null);
    setShowPublishModal(false);
  };

  const handlePublishVersion = async (input: PublishVersionInput) => {
    if (!testSetId) return;
    if (!publishAttemptToken.current) {
      publishAttemptToken.current = globalThis.crypto?.randomUUID?.() ?? `publish-${Date.now()}-${Math.random().toString(36).slice(2)}`;
    }
    setIsPublishing(true);
    setPublishError(null);
    setError(null);
    try {
      const response = await client.graphql({
        query: publishTestSetVersion,
        variables: { input: { testSetId, ...input, clientToken: publishAttemptToken.current } },
      });
      const published = response.data?.publishTestSetVersion;
      publishAttemptToken.current = null;
      setShowPublishModal(false);
      // Read from the response, not from `input`: a retry replays whatever the first try
      // published, which may have made a different choice about the active reference — and
      // the dialog's own inputs reset to their defaults each time it opens. Reporting the
      // request would announce a pointer move that never happened.
      const movedReference = published?.version != null && published.activeReference === published.version;
      setPublishedMessage(
        <FormattedMessage
          {...(movedReference ? messages.publishedMovedReference : messages.publishedKeptReference)}
          values={{ version: published?.version ?? '' }}
        />,
      );
    } catch (err) {
      logger.error('Error publishing test set version:', err);
      // The dialog stays open, holding the label, notes and active-reference choice the user
      // entered, so a retry sends the same token *and* the same input. Closing it would
      // reset those to their defaults, and the retry would publish something the user never
      // chose if the first try had genuinely failed.
      setPublishError(getErrorMessage(err, intl));
    } finally {
      setIsPublishing(false);
    }
  };

  const handleResetLabels = async () => {
    setIsResetting(true);
    setError(null);
    try {
      const response = await client.graphql({
        query: resetTestSetLabels,
        variables: { testSetId: testSetId ?? '' },
      });
      setShowClearDraftsModal(false);
      setResetConfirmText('');
      setLabelJob(null);
      setClearedMessage(response.data?.resetTestSetLabels?.lastAddResult ?? <FormattedMessage {...messages.allLabelsReset} />);
      fetchPage(1, [null]);
      setCurrentPageIndex(1);
    } catch (err) {
      logger.error('Error resetting labels:', err);
      setError(<FormattedMessage {...messages.resetFailed} />);
    } finally {
      setIsResetting(false);
    }
  };

  const handleClearDraftLabels = async () => {
    setIsClearingDrafts(true);
    setError(null);
    try {
      const response = await client.graphql({
        query: clearDraftLabels,
        variables: { testSetId: testSetId ?? '' },
      });
      setShowClearDraftsModal(false);
      // The job pointer is gone server-side, so drop the local banner with it.
      setLabelJob(null);
      setClearedMessage(response.data?.clearDraftLabels?.lastAddResult ?? <FormattedMessage {...messages.draftLabelsCleared} />);
      fetchPage(1, [null]);
      setCurrentPageIndex(1);
    } catch (err) {
      logger.error('Error clearing draft labels:', err);
      setError(<FormattedMessage {...messages.clearFailed} />);
    } finally {
      setIsClearingDrafts(false);
    }
  };

  const handleGenerateDraftLabels = async (configVersion?: string, objectKeys?: string[], configRevision?: number) => {
    if (!testSetId) return;
    setIsStartingLabels(true);
    setError(null);
    try {
      const response = await client.graphql({
        query: generateDraftLabels,
        variables: { input: { testSetId, configVersion, objectKeys, configRevision } },
      });
      const job = response.data?.generateDraftLabels;
      if (job) {
        setLabelJob({
          jobId: job.jobId,
          status: job.status,
          total: job.total ?? 0,
          labeled: job.labeled ?? 0,
          skippedAlreadyLabeled: job.skippedAlreadyLabeled ?? 0,
        });
        setShowLabelModal(false);
      }
    } catch (err) {
      logger.error('Error starting draft labeling:', err);
      // Surface the server's message: several are deliberate and actionable.
      const message = (err as { errors?: { message?: string }[] })?.errors?.[0]?.message;
      setError(message ? describeServerText(message, intl) : <FormattedMessage {...messages.startLabelingFailed} />);
    } finally {
      setIsStartingLabels(false);
    }
  };

  /**
   * Poll the labeling job while it runs; the resolver harvests finished documents
   * on read, so polling is what advances the job.
   *
   * Keyed on an explicit tick and never on fetchPage/pageTokens: a tick mutates
   * pageTokens, so depending on it would tear the effect down mid-flight and each
   * tick would cancel its own successor.
   */
  const [labelPollTick, setLabelPollTick] = useState(0);
  const [documentsStale, setDocumentsStale] = useState(false);
  const jobId = labelJob?.jobId;
  const jobRunning = labelJob?.status === 'RUNNING';

  useEffect(() => {
    if (!testSetId || !jobId || !jobRunning) return undefined;
    const timer = setTimeout(async () => {
      try {
        const response = await client.graphql({
          query: getDraftLabelJob,
          variables: { testSetId, jobId },
        });
        const job = response.data?.getDraftLabelJob;
        if (job) {
          setLabelJob({
            jobId: job.jobId,
            status: job.status,
            total: job.total ?? 0,
            labeled: job.labeled ?? 0,
            skippedAlreadyLabeled: job.skippedAlreadyLabeled ?? 0,
          });
          setDocumentsStale(true);
          if (job.status === 'FAILED') {
            setError(
              job.error ? (
                <FormattedMessage {...messages.labelingFailedWithReason} values={{ error: extractGraphQLErrorMessage(job.error, intl) }} />
              ) : (
                <FormattedMessage {...messages.labelingFailed} />
              ),
            );
          }
        }
      } catch (err) {
        logger.error('Error polling draft label job:', err);
      } finally {
        setLabelPollTick((n) => n + 1);
      }
    }, 5000);
    return () => clearTimeout(timer);
  }, [testSetId, jobId, jobRunning, labelPollTick]);

  // Table refresh lives in its own effect to keep fetchPage out of the poll
  // loop's dependencies.
  useEffect(() => {
    if (!documentsStale) return;
    setDocumentsStale(false);
    fetchPage(currentPageIndex, pageTokens);
  }, [documentsStale, currentPageIndex, pageTokens, fetchPage]);

  /**
   * The rows to show, already narrowed by the search. There is no filtering left to
   * do here: the server searched the whole set and `documents` is a page of the
   * matches, so filtering it again would be filtering a filter — and when this page
   * *was* the filter, a document two pages along read as "no results".
   */
  const filteredDocs = documents;

  /**
   * Why a version cannot be published right now, or `null` when it can. Passed to the
   * button as `disabledReason`, so every condition that dims the control also says
   * why — including the transient one, since a control that is dim for a reason it
   * does not give is the outcome this is meant to avoid.
   *
   * A version copies the labels as they stand, so the conditions are about whether the
   * set has settled: a copy taken while something is still writing freezes a half-written
   * set, permanently and under a version number. Permission is a separate check on the
   * control itself.
   *
   * The status branch comes before the empty check because a set still being copied
   * into has no documents *yet*, and "still copying" is the more useful of the two
   * true statements. `totalCount` is also `null` when the document read failed, which
   * is not the same as an empty set: checking it alone would leave the control live on
   * a page showing a load error and no documents.
   *
   * ⚠️ `null` status does not block. It has to be permitted — the field is unknown
   * until the first documents read returns — so this guard fails open by
   * construction, and the resolver returning `status` is what makes it bite. That is
   * asserted in `test_test_set_resolver.py`, not here.
   */
  const publishBlockedReason = isLoading
    ? intl.formatMessage(messages.blockedLoading)
    : labelJob?.status === 'RUNNING'
      ? intl.formatMessage(messages.blockedLabeling)
      : setStatus === 'FAILED'
        ? intl.formatMessage(messages.blockedFailed)
        : setStatus && setStatus !== 'COMPLETED'
          ? intl.formatMessage(messages.blockedInFlux, { status: setStatus, rawStatus: setStatus.toLowerCase() })
          : totalCount === 0 || (totalCount === null && documents.length === 0)
            ? intl.formatMessage(messages.blockedEmpty)
            : null;

  const hasConfidence = documents.some((d) => d.minConfidence !== null && d.minConfidence !== undefined);
  // Sorts the current page only: pagination is server-side and opaque, so a
  // set-wide ranking is not available here. The header says so whenever the page
  // is not the whole set, since a page-scoped order looks set-wide.
  const visibleDocs = (() => {
    if (sorting) {
      const comparator = sorting.column.sortingComparator;
      if (!comparator) return filteredDocs;
      const direction = sorting.isDescending ? -1 : 1;
      return [...filteredDocs].sort((a, b) => comparator(a, b) * direction);
    }
    if (worstFirst && hasConfidence) {
      return [...filteredDocs].sort((a, b) => {
        const av = a.minConfidence ?? Number.POSITIVE_INFINITY;
        const bv = b.minConfidence ?? Number.POSITIVE_INFINITY;
        return av - bv;
      });
    }
    return filteredDocs;
  })();

  const tableDescription =
    [
      hasConfidence ? intl.formatMessage(messages.descriptionConfidence) : null,
      // Sorting only, and only when the rows on screen are not all there is to
      // order. Search is no longer page-scoped, so the sentence no longer says it
      // is — and under a search what sorting falls short of is the matches, not
      // the set.
      searchText
        ? (matchCount ?? 0) > filteredDocs.length
          ? intl.formatMessage(messages.descriptionSortMatches)
          : null
        : totalCount !== null && totalCount > filteredDocs.length
          ? intl.formatMessage(messages.descriptionSortPage)
          : null,
      searchTruncated ? intl.formatMessage(messages.descriptionTruncated, { count: matchCount ?? 0 }) : null,
    ]
      .filter(Boolean)
      .join(' ') || undefined;

  /**
   * The table's count.
   *
   * Under a search this counts the matches in the **whole set**, because a page
   * count next to a search box reads as "this is everything that matches". The
   * server supplies it; it is not derivable from the rows on screen, which are one
   * page of the matches.
   *
   * No count at all while the first page is loading: '(0)' reads as "this set is
   * empty", which is a statement we cannot make yet and the one that most misleads.
   */
  const tableCounter = (() => {
    if (isLoading && filteredDocs.length === 0) return undefined;
    if (searchText) {
      // No count while this search's own count is still in flight. The counts are
      // cleared when the needle changes, so `null` here means "not answered yet",
      // and counting the rows instead would caption the previous search's page.
      if (matchCount === null && isLoading) return undefined;
      // A search whose count the server did not return — only possible against an
      // older resolver — falls back to counting the page rather than claiming a total.
      if (matchCount === null) return intl.formatMessage(messages.counterRows, { count: filteredDocs.length });
      // '+' because a truncated search scanned part of the set, so its count is a
      // floor. Dropping it would report a lower bound as a total.
      if (matchCount > filteredDocs.length) {
        return intl.formatMessage(searchTruncated ? messages.counterRowsOfMatchingAtLeast : messages.counterRowsOfMatching, {
          shown: filteredDocs.length,
          matches: matchCount,
        });
      }
      return intl.formatMessage(searchTruncated ? messages.counterMatchingAtLeast : messages.counterMatching, { matches: matchCount });
    }
    return totalCount !== null && totalCount > filteredDocs.length
      ? intl.formatMessage(messages.counterRowsOfTotal, { shown: filteredDocs.length, total: totalCount })
      : intl.formatMessage(messages.counterRows, { count: filteredDocs.length });
  })();

  return (
    <AppLayout
      headerSelector="#top-navigation"
      ariaLabels={appLayoutLabels}
      navigation={<Navigation />}
      navigationOpen={navigationOpen}
      onNavigationChange={({ detail }) => setNavigationOpen(detail.open)}
      toolsHide
      content={
        <ContentLayout
          header={
            <SpaceBetween size="xs">
              <BreadcrumbGroup
                items={[
                  { text: intl.formatMessage(messages.breadcrumbTestStudio), href: `#${TEST_STUDIO_PATH}?tab=sets` },
                  { text: testSetId ?? '', href: '' },
                ]}
              />
              <Header
                variant="h1"
                description={intl.formatMessage(messages.pageDescription)}
                actions={
                  // Set-level, so it belongs on the page header rather than in the
                  // Documents table's action row, which acts on rows. It sits here
                  // rather than on the table page because publishing completes the
                  // pass that Generate draft labels and Edit ground truth below begin.
                  canWrite ? (
                    // `disabledReason` rather than a wrapper's `title`: Cloudscape
                    // wires it as the button's own accessible description, and a
                    // disabled button is not focusable, so an ancestor tooltip reaches
                    // nobody using a keyboard or a screen reader.
                    <Button
                      onClick={openPublishDialog}
                      disabled={publishBlockedReason !== null}
                      disabledReason={publishBlockedReason ?? undefined}
                      loading={isPublishing}
                    >
                      <FormattedMessage {...messages.publishVersion} />
                    </Button>
                  ) : undefined
                }
              >
                <FormattedMessage {...messages.pageTitle} values={{ testSetId: testSetId ?? '' }} />
              </Header>
            </SpaceBetween>
          }
        >
          <SpaceBetween size="l">
            {error && <Alert type="error">{error}</Alert>}
            {tokenRefused && <ListRestartAlert onRestart={restartFromFirstPage} restarting={isLoading} />}

            {labelJob && labelJob.status === 'RUNNING' && (
              <Alert type="info">
                <StatusIndicator type="in-progress">
                  <FormattedMessage {...messages.labelingInProgress} values={{ labeled: labelJob.labeled, total: labelJob.total }} />
                  {labelJob.skippedAlreadyLabeled ? (
                    <>
                      {' '}
                      <FormattedMessage {...messages.labelingSkipping} values={{ count: labelJob.skippedAlreadyLabeled }} />
                    </>
                  ) : null}
                </StatusIndicator>
              </Alert>
            )}

            {clearedMessage && (
              <Alert type="success" dismissible onDismiss={() => setClearedMessage(null)}>
                <FormattedMessage {...messages.clearedNotice} values={{ result: clearedMessage }} />
              </Alert>
            )}

            {removedMessage && (
              <Alert type="success" dismissible onDismiss={() => setRemovedMessage(null)}>
                {removedMessage}
              </Alert>
            )}

            {publishedMessage && (
              <Alert type="success" dismissible onDismiss={() => setPublishedMessage(null)}>
                {publishedMessage}
              </Alert>
            )}

            {arrivalNotice && (
              <Alert
                type={arrivalNotice.type}
                dismissible
                onDismiss={() => {
                  stopArrivalWatch();
                  setArrivalNotice(null);
                }}
              >
                {arrivalNotice.text}
              </Alert>
            )}

            {labelJob && labelJob.status === 'COMPLETED' && (
              <Alert type="success" dismissible onDismiss={() => setLabelJob(null)}>
                {labelJob.skippedAlreadyLabeled ? (
                  <FormattedMessage
                    {...messages.labelingCompleteWithSkips}
                    values={{ labeled: labelJob.labeled, skipped: labelJob.skippedAlreadyLabeled }}
                  />
                ) : (
                  <FormattedMessage {...messages.labelingComplete} values={{ labeled: labelJob.labeled }} />
                )}
              </Alert>
            )}

            <Table
              header={
                <Header
                  counter={tableCounter}
                  description={tableDescription}
                  actions={
                    <SpaceBetween direction="horizontal" size="xs">
                      {hasConfidence && (
                        <Button
                          onClick={() => {
                            // A column sort overrides worst-first, so while one is
                            // active this button re-applies worst-first rather than
                            // toggling away an order that is not on screen.
                            setWorstFirst((prev) => (sorting ? true : !prev));
                            setSorting(null);
                          }}
                        >
                          <FormattedMessage {...(worstFirst && !sorting ? messages.sortByName : messages.sortWorstFirst)} />
                        </Button>
                      )}
                      <ButtonDropdown
                        items={[
                          { id: 'add-processed', text: intl.formatMessage(messages.addFromProcessed) },
                          {
                            id: 'add-pattern',
                            text: intl.formatMessage(messages.addFromBucket),
                            disabled: !isAdmin,
                            disabledReason: intl.formatMessage(messages.administratorsOnly),
                          },
                          { id: 'add-upload', text: intl.formatMessage(messages.addFromZip) },
                          {
                            id: 'add-generate',
                            text: intl.formatMessage(messages.addGenerate),
                            disabled: !generatorAvailable || !canWrite,
                            disabledReason: !generatorAvailable
                              ? intl.formatMessage(messages.generatorMissing)
                              : intl.formatMessage(messages.generateWritersOnly),
                          },
                        ]}
                        onItemClick={({ detail }) => {
                          if (detail.id === 'add-processed') setAddDocsMode('documents');
                          else if (detail.id === 'add-pattern') setAddDocsMode('pattern');
                          else if (detail.id === 'add-upload') setAddDocsMode('upload');
                          else if (detail.id === 'add-generate') setShowGenerateModal(true);
                        }}
                        disabled={isLoading}
                        expandToViewport
                      >
                        <FormattedMessage {...messages.addDocuments} />
                      </ButtonDropdown>
                      <Button
                        iconName="gen-ai"
                        onClick={() => setShowLabelModal(true)}
                        loading={isStartingLabels}
                        disabled={isLoading || labelJob?.status === 'RUNNING' || totalCount === 0}
                      >
                        <FormattedMessage {...messages.generateDraftLabelsButton} />
                      </Button>
                      {/* Routed through the effort estimate rather than straight to
                          the queue, so "how much to review" is decided before
                          committing a team. */}
                      <Button onClick={() => setShowEffortModal(true)} iconName="user-profile">
                        <FormattedMessage {...editGroundTruthMessages.label} />
                      </Button>
                      {/* Needed because the harvest only replaces a draft when the
                          new run produces a section for it: a run that splits
                          differently leaves orphan sections behind. */}
                      {/* The only action here that destroys work. It sat in the
                          same row as Refresh and Edit ground truth with identical styling,
                          so nothing but the label distinguished it. */}
                      <Button
                        iconName="remove"
                        onClick={() => setShowClearDraftsModal(true)}
                        disabled={isLoading || labelJob?.status === 'RUNNING'}
                      >
                        <FormattedMessage {...messages.clearDraftLabelsButton} />
                      </Button>
                      <span
                        title={
                          selectedItems.length === 0
                            ? intl.formatMessage(messages.selectToRemove)
                            : labelJob?.status === 'RUNNING'
                              ? intl.formatMessage(messages.waitForLabeling)
                              : undefined
                        }
                      >
                        <Button
                          iconName="remove"
                          onClick={() => setShowRemoveModal(true)}
                          disabled={selectedItems.length === 0 || isLoading || labelJob?.status === 'RUNNING'}
                        >
                          <FormattedMessage {...messages.remove} />
                        </Button>
                      </span>
                      <Button
                        iconName="refresh"
                        onClick={() => (tokenRefused ? restartFromFirstPage() : fetchPage(currentPageIndex, pageTokens))}
                        disabled={isLoading}
                      >
                        <FormattedMessage {...messages.refresh} />
                      </Button>
                    </SpaceBetween>
                  }
                >
                  <FormattedMessage {...messages.documentsHeader} />
                </Header>
              }
              columnDefinitions={[
                {
                  id: 'thumbnail',
                  header: intl.formatMessage(messages.columnPreview),
                  cell: (item: TestSetDocumentItem) =>
                    testSetBucket ? <TestDocThumbnail bucket={testSetBucket} inputKey={item.inputKey} /> : null,
                  width: 130,
                },
                {
                  id: 'objectKey',
                  header: intl.formatMessage(messages.columnDocument),
                  cell: (item: TestSetDocumentItem) => (
                    <Link href={testSetAnnotateHref(testSetId ?? '', item.objectKey, 'test-studio')}>{item.objectKey}</Link>
                  ),
                  sortingComparator: byObjectKey,
                },
                {
                  id: 'labelSource',
                  // Provenance of the extracted field values only — not of class or
                  // split labels, which are separate things.
                  header: intl.formatMessage(messages.columnExtractionLabels),
                  cell: (item: TestSetDocumentItem) => renderLabelSource(item.labelSource),
                  sortingComparator: compareByLabelSource,
                },
                {
                  id: 'alertCount',
                  header: intl.formatMessage(messages.columnConfidenceAlerts),
                  cell: (item: TestSetDocumentItem) =>
                    renderAlertCount(item.alertCount, item.fieldCount, item.minConfidence, item.confidenceThreshold, locale),
                  sortingComparator: compareByAlertCount,
                },
                {
                  id: 'reviewState',
                  // The only column that moves as annotation progresses; confidence
                  // alerts are the model's own assessment and review never changes
                  // them.
                  header: intl.formatMessage(messages.columnReviewState),
                  cell: (item: TestSetDocumentItem) => renderReviewState(item.labelSource),
                  sortingComparator: compareByReviewState,
                },
                {
                  id: 'size',
                  header: intl.formatMessage(messages.columnSize),
                  cell: (item: TestSetDocumentItem) => formatSize(item.size, locale, intl),
                },
                {
                  id: 'lastModified',
                  header: intl.formatMessage(messages.columnLastModified),
                  cell: (item: TestSetDocumentItem) => (item.lastModified ? formatDateTime(new Date(item.lastModified)) : '-'),
                },
                {
                  id: 'sections',
                  header: intl.formatMessage(messages.columnGtSections),
                  cell: (item: TestSetDocumentItem) => item.sections.length,
                },
                {
                  id: 'rowActions',
                  header: '',
                  // Explicit width: as the last column with an empty header this
                  // collapses and the label wraps one character per line.
                  width: 120,
                  cell: (item: TestSetDocumentItem) => (
                    <Box variant="span" fontSize="body-s">
                      <Link href={testSetAnnotateHref(testSetId ?? '', item.objectKey, 'test-studio')}>
                        <FormattedMessage {...messages.edit} />
                      </Link>
                    </Box>
                  ),
                },
              ]}
              items={visibleDocs}
              // The chevrons are rendered by any column that declares a sorting
              // basis, but the state is the caller's: without these three the
              // headers invited a click that could do nothing.
              sortingColumn={sorting?.column}
              sortingDescending={sorting?.isDescending}
              onSortingChange={({ detail }) => setSorting({ column: detail.sortingColumn, isDescending: Boolean(detail.isDescending) })}
              selectionType="multi"
              selectedItems={selectedItems}
              onSelectionChange={({ detail }) => setSelectedItems(detail.selectedItems)}
              ariaLabels={{
                selectionGroupLabel: intl.formatMessage(messages.selectionGroup),
                allItemsSelectionLabel: () => intl.formatMessage(messages.selectAllOnPage),
                itemSelectionLabel: (_data, item) => intl.formatMessage(messages.selectDocument, { name: item.objectKey }),
              }}
              loading={isLoading}
              loadingText={intl.formatMessage(messages.loadingDocuments)}
              trackBy="inputKey"
              filter={
                <TextFilter
                  filteringText={filterText}
                  filteringPlaceholder={intl.formatMessage(messages.findDocuments)}
                  filteringAriaLabel={intl.formatMessage(messages.findDocuments)}
                  onChange={({ detail }) => setFilterText(detail.filteringText)}
                />
              }
              pagination={
                <Pagination
                  currentPageIndex={currentPageIndex}
                  pagesCount={hasMore ? currentPageIndex + 1 : currentPageIndex}
                  openEnd={hasMore}
                  disabled={tokenRefused}
                  onChange={({ detail }) => handlePageChange(detail.currentPageIndex)}
                />
              }
              empty={
                <Box textAlign="center" color="inherit">
                  <b>
                    <FormattedMessage {...messages.noDocuments} />
                  </b>
                  <Box variant="p" color="inherit">
                    {/* "in this test set", not "on this page": the search ran over the
                        whole set, so this is now a statement about the set.

                        Keyed on `searchText`, NOT on `filterText`. `filterText` is
                        what is in the box, which runs ahead of the rows by the
                        debounce plus a round trip — so clearing the box after a
                        search that matched nothing would, for that window, tell the
                        user "this test set has no documents" about a set full of
                        them, and while typing it would quote a needle the server has
                        not answered about yet. `searchText` is '' exactly when the
                        server was last asked without a search, which is the
                        condition this sentence is about. */}
                    {searchText ? (
                      <FormattedMessage {...messages.noMatch} values={{ search: searchText }} />
                    ) : (
                      <FormattedMessage {...messages.emptySet} />
                    )}
                  </Box>
                </Box>
              }
            />

            <GenerateDraftLabelsModal
              setTotalCount={totalCount}
              visible={showLabelModal}
              testSetId={testSetId ?? ''}
              submitting={isStartingLabels}
              onDismiss={() => setShowLabelModal(false)}
              onSubmit={handleGenerateDraftLabels}
            />

            <PublishVersionModal
              visible={showPublishModal}
              testSetId={testSetId ?? ''}
              documentCount={totalCount}
              latestVersion={latestVersion}
              submitting={isPublishing}
              error={publishError}
              onDismiss={dismissPublishDialog}
              onConfirm={handlePublishVersion}
            />

            <RemoveDocumentsModal
              visible={showRemoveModal}
              documents={selectedItems}
              remaining={Math.max(0, (totalCount ?? filteredDocs.length) - selectedItems.length)}
              submitting={isRemoving}
              onDismiss={() => setShowRemoveModal(false)}
              onConfirm={handleRemoveDocuments}
            />

            <AddDocumentsModals
              testSet={testSetId ? { id: testSetId, name: testSetId } : null}
              mode={addDocsMode}
              onDismiss={() => setAddDocsMode(null)}
              onSubmitted={({ message }) => {
                setAddDocsMode(null);
                watchForArrival(<FormattedMessage {...messages.addSubmitted} values={{ message }} />);
              }}
            />

            {generatorAvailable && testSetId && (
              <GenerateSyntheticDataModal
                visible={showGenerateModal}
                initialDestination={{ testSetId, label: testSetId }}
                onDismiss={() => setShowGenerateModal(false)}
                onStarted={(startedJobId) => {
                  setShowGenerateModal(false);
                  watchGeneration(startedJobId);
                }}
              />
            )}

            <ReviewEffortModal
              visible={showEffortModal}
              testSetId={testSetId ?? ''}
              onDismiss={() => setShowEffortModal(false)}
              onContinue={() => {
                setShowEffortModal(false);
                navigate(testSetAnnotateHref(testSetId ?? '').replace(/^#/, ''));
              }}
              onReviewDocuments={() => {
                setShowEffortModal(false);
                navigate(testSetReviewedHref(testSetId ?? '').replace(/^#/, ''));
              }}
            />

            <Modal
              visible={showClearDraftsModal}
              onDismiss={() => setShowClearDraftsModal(false)}
              header={<FormattedMessage {...messages.clearDraftsHeader} />}
              footer={
                <Box float="right">
                  <SpaceBetween direction="horizontal" size="xs">
                    <Button variant="link" onClick={() => setShowClearDraftsModal(false)}>
                      <FormattedMessage {...messages.cancel} />
                    </Button>
                    {/* Names what will be deleted, so the confirm button is not
                        interchangeable with every other primary in the app. */}
                    <Button variant="primary" iconName="remove" onClick={handleClearDraftLabels} loading={isClearingDrafts}>
                      <FormattedMessage {...messages.deleteDraftLabels} />
                    </Button>
                  </SpaceBetween>
                </Box>
              }
            >
              <SpaceBetween size="s">
                <Box>
                  <FormattedMessage {...messages.clearDraftsBody} />
                </Box>
                {/* Only draft-machine labels are removed; reviewed, uploaded and
                    generated ground truth survives a re-label. */}
                <Alert type="info">
                  <FormattedMessage {...messages.clearDraftsKept} values={{ b: bold }} />
                </Alert>

                {/* Collapsed by default and Admin-only: a full reset discards the
                    team's confirmed annotations, so it is deliberately harder to
                    reach than the safe action above and requires the set id typed
                    to confirm. */}
                {isAdmin && (
                  <ExpandableSection headerText={<FormattedMessage {...messages.advanced} />} variant="footer">
                    <SpaceBetween size="s">
                      <Alert type="warning" header={<FormattedMessage {...messages.resetHeader} />}>
                        <FormattedMessage {...messages.resetBody} values={{ b: bold }} />
                        <Box variant="p" padding={{ top: 'xs' }}>
                          <FormattedMessage {...messages.resetNoUndo} />
                        </Box>
                      </Alert>
                      <FormField
                        label={<FormattedMessage {...messages.resetConfirmLabel} values={{ b: bold, testSetId: testSetId ?? '' }} />}
                      >
                        <Input
                          value={resetConfirmText}
                          onChange={({ detail }) => setResetConfirmText(detail.value)}
                          placeholder={testSetId}
                          disabled={isResetting}
                        />
                      </FormField>
                      <Button onClick={handleResetLabels} loading={isResetting} disabled={resetConfirmText !== testSetId}>
                        <FormattedMessage {...messages.resetAllLabels} />
                      </Button>
                    </SpaceBetween>
                  </ExpandableSection>
                )}
              </SpaceBetween>
            </Modal>
          </SpaceBetween>
        </ContentLayout>
      }
    />
  );
};

export default TestSetDetail;
