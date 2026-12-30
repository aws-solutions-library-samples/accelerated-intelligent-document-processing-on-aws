// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useState, useCallback } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { defineMessages, FormattedMessage, useIntl, type MessageDescriptor, type NoMessageValues } from 'react-intl';
import useLocaleCollection from '../../hooks/use-locale-collection';
import {
  Container,
  Header,
  SpaceBetween,
  Button,
  ButtonDropdown,
  Table,
  Box,
  Modal,
  FormField,
  Input,
  Alert,
  Badge,
  Select,
  StatusIndicator,
  Link,
  Popover,
} from '@cloudscape-design/components';
import { generateClient } from '../../api/client-shim';
import useUserRole from '../../hooks/use-user-role';
import { deleteTestSets, getTestSets, estimateReviewEffort, getDraftLabelJob, updateTestSet } from '../../graphql/generated';
import type { DocumentClassType } from '../../graphql/generated/schema-types';
import { getErrorMessage } from '../../utils/errorUtils';
import { describeServerText, extractGraphQLErrorMessage } from '../../hooks/utils/graphql-error';
import useSyntheticDataGenerator from '../../hooks/use-synthetic-data-generator';
import GenerateSyntheticDataModal from './GenerateSyntheticDataModal';
import CreateTestSetWizard from './CreateTestSetWizard';
import AddDocumentsModals, { type AddDocumentsMode } from './AddDocumentsModals';
import { LabelAccuracyLegend, labelAccuracyLegendTrigger, renderLabelAccuracy } from './TestSetDetail';
import { testSetDetailHref, testSetAnnotateHref, testSetReviewedHref } from '../../routes/constants';
import { editGroundTruthMessages } from '../common/labels';
import ReviewEffortModal from './ReviewEffortModal';
import { useFormatters } from '../../i18n/format';
import { compareByShownText } from '../../i18n/collate';
import { columnWidthsKey, headerMinWidth } from './headerWidths';
import { documentClassTypeLabel, documentClassTypeOptions } from './testSetOptions';
import { colorTextBodySecondary, colorTextStatusInactive } from '@cloudscape-design/design-tokens';

const client = generateClient();

const deleteMessages = defineMessages<{
  partlyDeleted: { readonly deleted: number; readonly total: number; readonly reason: string };
  notDeleted: { readonly reason: string };
  outcomeUnknown: { readonly reason: string };
}>({
  partlyDeleted: {
    id: 'testStudio.testSets.delete.partlyDeleted',
    defaultMessage: 'Deleted {deleted} of {total, plural, one {# test set} other {# test sets}}. {reason}',
    description:
      'Error shown on the Test Sets page when a delete of several test sets removed some and not others. {reason} is the server’s message naming each test set that was refused (busy) or failed, and why.',
  },
  outcomeUnknown: {
    id: 'testStudio.testSets.delete.outcomeUnknown',
    defaultMessage: 'Some test sets may not have been deleted, and the list could not be reloaded to show which: {reason}',
    description:
      'Error shown on the Test Sets page when a delete of test sets was partly refused or failed and the list then failed to reload. {reason} is the server’s message from the delete.',
  },
  notDeleted: {
    id: 'testStudio.testSets.delete.notDeleted',
    defaultMessage: 'Failed to delete test sets: {reason}',
    description: 'Error shown on the Test Sets page when none of the selected test sets was deleted. {reason} is the server’s message.',
  },
});

const generationMessages = defineMessages<{
  generating: NoMessageValues;
  starting: NoMessageValues;
  started: { readonly label: string };
  completed: { readonly name: string };
  failed: { readonly name: string; readonly reason: string };
  unknownError: NoMessageValues;
  unnamedJob: NoMessageValues;
}>({
  generating: {
    id: 'testStudio.testSets.generation.generating',
    defaultMessage: 'Generating…',
    description:
      'Status of a test set row on the Test Sets page while synthetic documents are being generated for it and the generator has not yet reported its progress.',
  },
  starting: {
    id: 'testStudio.testSets.generation.starting',
    defaultMessage: 'Starting generation',
    description:
      'Status of a test set row on the Test Sets page in the moment after a synthetic-document generation job is submitted, before the generator reports its progress.',
  },
  started: {
    id: 'testStudio.testSets.generation.started',
    defaultMessage: 'Synthetic data generation started for "{label}". The test set is listed with its progress until generation completes.',
    description:
      'Success message on the Test Sets page after a synthetic-document generation job is submitted. {label} is the test set name or generation label the user chose. The set is listed straight away with a Generating status.',
  },
  completed: {
    id: 'testStudio.testSets.generation.completed',
    defaultMessage: 'Synthetic data generation complete: "{name}".',
    description:
      'Success message on the Test Sets page when a synthetic-document generation job finishes. {name} is the test set name or generation label the job runs under.',
  },
  failed: {
    id: 'testStudio.testSets.generation.failed',
    defaultMessage: 'Synthetic data generation failed for "{name}": {reason}',
    description:
      'Error shown on the Test Sets page when a synthetic-document generation job fails. {name} is the test set name or generation label the job runs under; {reason} is the generator’s error message, untranslated, or the unknown-error text when it gave none.',
  },
  unknownError: {
    id: 'testStudio.testSets.generation.unknownError',
    defaultMessage: 'unknown error',
    description:
      'The reason given, in lower case after a colon, in the Test Sets page’s generation-failed message when the generator reported no error message.',
  },
  unnamedJob: {
    id: 'testStudio.testSets.generation.unnamedJob',
    defaultMessage: 'Synthetic documents',
    description:
      'Name a test set row on the Test Sets page is listed under while a synthetic-document generation job started elsewhere (for example from Quick Start) runs without a test set name or configuration version.',
  },
});

/** A notice: text, or a message worded when shown; `reasonFrom` is an error whose text, worded when shown, is its {reason}. */
type Notice =
  | string
  | { readonly message: MessageDescriptor; readonly values?: Record<string, string | number>; readonly reasonFrom?: unknown };

const messages = defineMessages<{
  updatedNotice: { readonly name: string; readonly count: number };
  loadFailed: { readonly reason: string };
  loadFailedUnknown: NoMessageValues;
  refreshFailed: { readonly reason: string };
  noneSelected: NoMessageValues;
  descriptionTooLong: NoMessageValues;
  updated: { readonly name: string };
  updateNoData: NoMessageValues;
  updateFailed: { readonly reason: string };
  deleted: { readonly count: number };
  columnName: NoMessageValues;
  columnId: NoMessageValues;
  columnDescription: NoMessageValues;
  columnFilePattern: NoMessageValues;
  columnFiles: NoMessageValues;
  columnSource: NoMessageValues;
  sourceSynthetic: NoMessageValues;
  sourceUploaded: NoMessageValues;
  sourceMixed: NoMessageValues;
  columnLabels: NoMessageValues;
  labeling: NoMessageValues;
  labelingFailed: NoMessageValues;
  labelUnlabeled: NoMessageValues;
  labelDraft: NoMessageValues;
  labelLabeled: NoMessageValues;
  columnVersion: NoMessageValues;
  versionDraft: NoMessageValues;
  versionActive: { readonly version: number };
  versionNoRef: { readonly version: number };
  versionBehind: { readonly version: number };
  columnClassType: NoMessageValues;
  columnStatus: NoMessageValues;
  statusQueued: NoMessageValues;
  statusCopying: NoMessageValues;
  statusUpdating: NoMessageValues;
  statusCompleted: NoMessageValues;
  statusFailed: NoMessageValues;
  updatingBadge: NoMessageValues;
  failedWhy: NoMessageValues;
  columnCreated: NoMessageValues;
  pageDescription: NoMessageValues;
  refresh: NoMessageValues;
  browseDocuments: NoMessageValues;
  addDocuments: NoMessageValues;
  fromProcessed: NoMessageValues;
  fromBucket: NoMessageValues;
  adminsOnly: NoMessageValues;
  fromZip: NoMessageValues;
  editDetails: NoMessageValues;
  delete: NoMessageValues;
  actions: NoMessageValues;
  createTestSet: NoMessageValues;
  heading: { readonly count: number };
  loading: NoMessageValues;
  emptyTitle: NoMessageValues;
  emptyBody: NoMessageValues;
  editHeader: NoMessageValues;
  cancel: NoMessageValues;
  save: NoMessageValues;
  editNameLabel: NoMessageValues;
  editDescriptionLabel: NoMessageValues;
  editDescriptionHelp: NoMessageValues;
  editDescriptionPlaceholder: NoMessageValues;
  editClassTypeLabel: NoMessageValues;
  editClassTypeHelp: NoMessageValues;
  deleteHeader: NoMessageValues;
  deleteConfirmButton: NoMessageValues;
  deleteQuestion: { readonly count: number };
}>({
  updatedNotice: {
    id: 'testStudio.testSets.updatedNotice',
    defaultMessage: 'Test set "{name}" updated — now {count, plural, one {# document} other {# documents}}.',
    description:
      'Success message on the Test Sets page when documents finished being added to a test set. {name} is the test set name; {count} is the number of documents it now holds.',
  },
  loadFailed: {
    id: 'testStudio.testSets.loadFailed',
    defaultMessage: 'Failed to load test sets: {reason}',
    description:
      'Error on the Test Sets page when the list could not be loaded. {reason} is the error text, usually from the server and untranslated, or the unknown-error text.',
  },
  loadFailedUnknown: {
    id: 'testStudio.testSets.loadFailedUnknown',
    defaultMessage: 'Failed to load test sets: Unknown error',
    description: 'Error on the Test Sets page when the list could not be loaded and the failure carried no message.',
  },
  refreshFailed: {
    id: 'testStudio.testSets.refreshFailed',
    defaultMessage: 'Failed to refresh test sets: {reason}',
    description:
      'Error on the Test Sets page when the refresh button failed to reload the list. {reason} is the error text, usually from the server, untranslated.',
  },
  noneSelected: {
    id: 'testStudio.testSets.noneSelected',
    defaultMessage: 'No test set selected',
    description: 'Error in the Edit Test Set dialog of the Test Sets page when the user saves with no test set selected.',
  },
  descriptionTooLong: {
    id: 'testStudio.testSets.descriptionTooLong',
    defaultMessage: 'Description cannot exceed 500 characters',
    description:
      'Error in the Edit Test Set dialog of the Test Sets page, and under its Description field, when the description is longer than 500 characters.',
  },
  updated: {
    id: 'testStudio.testSets.updated',
    defaultMessage: 'Successfully updated test set "{name}"',
    description: 'Success message on the Test Sets page after the Edit Test Set dialog saved. {name} is the test set name.',
  },
  updateNoData: {
    id: 'testStudio.testSets.updateNoData',
    defaultMessage: 'Failed to update test set - no data returned',
    description: 'Error in the Edit Test Set dialog of the Test Sets page when the server answered the save without the updated test set.',
  },
  updateFailed: {
    id: 'testStudio.testSets.updateFailed',
    defaultMessage: 'Failed to update test set: {reason}',
    description:
      'Error in the Edit Test Set dialog of the Test Sets page when the save failed. {reason} is the error text, usually from the server, untranslated.',
  },
  deleted: {
    id: 'testStudio.testSets.deleted',
    defaultMessage: 'Successfully deleted {count, plural, one {# test set} other {# test sets}}',
    description: 'Success message on the Test Sets page after a delete. {count} is the number of test sets deleted (at least 1).',
  },
  columnName: {
    id: 'testStudio.testSets.columnName',
    defaultMessage: 'Test Set Name',
    description: 'Column header of the Test Sets table: the test set name, a link to its page.',
  },
  columnId: {
    id: 'testStudio.testSets.columnId',
    defaultMessage: 'Test Set ID',
    description: 'Column header of the Test Sets table: the test set id.',
  },
  columnDescription: {
    id: 'testStudio.testSets.columnDescription',
    defaultMessage: 'Description',
    description: 'Column header of the Test Sets table: the test set description.',
  },
  columnFilePattern: {
    id: 'testStudio.testSets.columnFilePattern',
    defaultMessage: 'File Pattern',
    description: 'Column header of the Test Sets table: the file pattern the set was created from, if any.',
  },
  columnFiles: {
    id: 'testStudio.testSets.columnFiles',
    defaultMessage: 'Files',
    description: 'Column header of the Test Sets table: the number of documents in the set. Short.',
  },
  columnSource: {
    id: 'testStudio.testSets.columnSource',
    defaultMessage: 'Source',
    description: 'Column header of the Test Sets table: where the documents came from (synthetic, uploaded, mixed).',
  },
  sourceSynthetic: {
    id: 'testStudio.testSets.sourceSynthetic',
    defaultMessage: 'Synthetic',
    description: 'Badge in the Source column of the Test Sets table: the documents were generated. Short.',
  },
  sourceUploaded: {
    id: 'testStudio.testSets.sourceUploaded',
    defaultMessage: 'Uploaded',
    description: 'Badge in the Source column of the Test Sets table: the documents were uploaded or picked from a bucket. Short.',
  },
  sourceMixed: {
    id: 'testStudio.testSets.sourceMixed',
    defaultMessage: 'Mixed',
    description: 'Badge in the Source column of the Test Sets table: some documents were generated and some uploaded. Short.',
  },
  columnLabels: {
    id: 'testStudio.testSets.columnLabels',
    defaultMessage: 'Labels',
    description: 'Column header of the Test Sets table: the state of the set’s ground-truth labels.',
  },
  labeling: {
    id: 'testStudio.testSets.labeling',
    defaultMessage: 'Labeling',
    description: 'Status in the Labels column of the Test Sets table while a draft-labeling job runs for the set. Short.',
  },
  labelingFailed: {
    id: 'testStudio.testSets.labelingFailed',
    defaultMessage: 'Labeling failed',
    description: 'Status in the Labels column of the Test Sets table when the set’s draft-labeling job failed. Short.',
  },
  labelUnlabeled: {
    id: 'testStudio.testSets.labelUnlabeled',
    defaultMessage: 'Unlabeled',
    description: 'Badge in the Labels column of the Test Sets table: the set has documents without ground truth. Short.',
  },
  labelDraft: {
    id: 'testStudio.testSets.labelDraft',
    defaultMessage: 'Draft (machine)',
    description: 'Badge in the Labels column of the Test Sets table: the labels are machine drafts not yet reviewed. Short.',
  },
  labelLabeled: {
    id: 'testStudio.testSets.labelLabeled',
    defaultMessage: 'Labeled',
    description: 'Badge in the Labels column of the Test Sets table: every document has reviewed ground truth. Short.',
  },
  columnVersion: {
    id: 'testStudio.testSets.columnVersion',
    defaultMessage: 'Version',
    description: 'Column header of the Test Sets table: the published version runs are scored against.',
  },
  versionDraft: {
    id: 'testStudio.testSets.versionDraft',
    defaultMessage: 'draft',
    description: 'Value of the Version column of the Test Sets table when the set has no published version yet. Lower case in English.',
  },
  versionActive: {
    id: 'testStudio.testSets.versionActive',
    defaultMessage: 'v{version}',
    description:
      'Badge in the Version column of the Test Sets table: the active reference version. {version} is its number; v abbreviates version.',
  },
  versionNoRef: {
    id: 'testStudio.testSets.versionNoRef',
    defaultMessage: 'v{version} (no ref)',
    description:
      'Badge in the Version column of the Test Sets table when versions are published but none is the active reference. {version} is the latest version number; "ref" abbreviates reference.',
  },
  versionBehind: {
    id: 'testStudio.testSets.versionBehind',
    defaultMessage: '· latest v{version}',
    description:
      'Note after the version badge in the Version column of the Test Sets table when a newer version is published than the active reference. {version} is the latest version number. The middle dot separates it from the badge.',
  },
  columnClassType: {
    id: 'testStudio.testSets.columnClassType',
    defaultMessage: 'Classification Type',
    description:
      'Column header of the Test Sets table: the document classification type of the set (single class, multi class, packet splitting).',
  },
  columnStatus: {
    id: 'testStudio.testSets.columnStatus',
    defaultMessage: 'Status',
    description: 'Column header of the Test Sets table: the state of the set (being copied, completed, failed, ...).',
  },
  statusQueued: {
    id: 'testStudio.testSets.statusQueued',
    defaultMessage: 'QUEUED',
    description:
      'Status of a test set in the Status column of the Test Sets table: waiting for its documents to be copied. Shown in capitals in English.',
  },
  statusCopying: {
    id: 'testStudio.testSets.statusCopying',
    defaultMessage: 'COPYING',
    description:
      'Status of a test set in the Status column of the Test Sets table: its documents are being copied in. Shown in capitals in English.',
  },
  statusUpdating: {
    id: 'testStudio.testSets.statusUpdating',
    defaultMessage: 'UPDATING',
    description:
      'Status of a test set in the Status column of the Test Sets table: documents are being added. Shown in capitals in English.',
  },
  statusCompleted: {
    id: 'testStudio.testSets.statusCompleted',
    defaultMessage: 'COMPLETED',
    description: 'Status of a test set in the Status column of the Test Sets table: ready to use. Shown in capitals in English.',
  },
  statusFailed: {
    id: 'testStudio.testSets.statusFailed',
    defaultMessage: 'FAILED',
    description:
      'Status of a test set in the Status column of the Test Sets table: creating it failed, with no reason recorded. Shown in capitals in English.',
  },
  updatingBadge: {
    id: 'testStudio.testSets.updatingBadge',
    defaultMessage: 'Updating...',
    description: 'Badge in the Status column of the Test Sets table while documents are being added to the set. Short.',
  },
  failedWhy: {
    id: 'testStudio.testSets.failedWhy',
    defaultMessage: 'FAILED — why?',
    description:
      'Status in the Status column of the Test Sets table when creating the set failed with a reason; clicking it opens the reason. FAILED is the status, in capitals in English.',
  },
  columnCreated: {
    id: 'testStudio.testSets.columnCreated',
    defaultMessage: 'Created',
    description: 'Column header of the Test Sets table: the date the set was created.',
  },
  pageDescription: {
    id: 'testStudio.testSets.pageDescription',
    defaultMessage: 'Manage test sets for document processing',
    description: 'Description under the "Test Sets" heading of the Test Sets page.',
  },
  refresh: {
    id: 'testStudio.testSets.refresh',
    defaultMessage: 'Refresh test set list',
    description: 'Screen-reader label of the refresh icon button of the Test Sets page.',
  },
  browseDocuments: {
    id: 'testStudio.testSets.browseDocuments',
    defaultMessage: 'Browse documents',
    description: 'Item of the Actions menu of the Test Sets page: opens the selected set’s page.',
  },
  addDocuments: {
    id: 'testStudio.testSets.addDocuments',
    defaultMessage: 'Add documents',
    description: 'Item of the Actions menu of the Test Sets page that opens a submenu of ways to add documents to the selected set.',
  },
  fromProcessed: {
    id: 'testStudio.testSets.fromProcessed',
    defaultMessage: 'From processed documents',
    description: 'Item of the "Add documents" submenu of the Test Sets page: pick documents the solution already processed.',
  },
  fromBucket: {
    id: 'testStudio.testSets.fromBucket',
    defaultMessage: 'From files in a bucket',
    description: 'Item of the "Add documents" submenu of the Test Sets page: pick files in an S3 bucket by file pattern.',
  },
  adminsOnly: {
    id: 'testStudio.testSets.adminsOnly',
    defaultMessage: 'Administrators only',
    description:
      'Reason shown beside the disabled "From files in a bucket" item of the Test Sets page’s Actions menu for a user who is not an Admin.',
  },
  fromZip: {
    id: 'testStudio.testSets.fromZip',
    defaultMessage: 'From a zip upload',
    description: 'Item of the "Add documents" submenu of the Test Sets page: upload a zip of documents.',
  },
  editDetails: {
    id: 'testStudio.testSets.editDetails',
    defaultMessage: 'Edit details',
    description: 'Item of the Actions menu of the Test Sets page: opens the Edit Test Set dialog for the selected set.',
  },
  delete: {
    id: 'testStudio.testSets.delete',
    defaultMessage: 'Delete',
    description: 'Item of the Actions menu of the Test Sets page: asks to delete the selected sets.',
  },
  actions: {
    id: 'testStudio.testSets.actions',
    defaultMessage: 'Actions',
    description: 'Menu button of the Test Sets page with the actions on the selected test sets. Short.',
  },
  createTestSet: {
    id: 'testStudio.testSets.createTestSet',
    defaultMessage: 'Create test set',
    description: 'Primary button of the Test Sets page that opens the Create test set wizard.',
  },
  heading: {
    id: 'testStudio.testSets.heading',
    defaultMessage: 'Test Sets ({count, number})',
    description: 'Heading of the Test Sets page. {count} is the number of test sets listed.',
  },
  loading: {
    id: 'testStudio.testSets.loading',
    defaultMessage: 'Loading test sets...',
    description: 'Text of the Test Sets table while the list loads.',
  },
  emptyTitle: {
    id: 'testStudio.testSets.emptyTitle',
    defaultMessage: 'No test sets',
    description: 'Bold title of the empty Test Sets table.',
  },
  emptyBody: {
    id: 'testStudio.testSets.emptyBody',
    defaultMessage: 'No test sets to display.',
    description: 'Text under the title of the empty Test Sets table.',
  },
  editHeader: {
    id: 'testStudio.testSets.editHeader',
    defaultMessage: 'Edit Test Set',
    description: 'Heading of the Edit Test Set dialog of the Test Sets page.',
  },
  cancel: {
    id: 'testStudio.testSets.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the Edit Test Set and delete confirmation dialogs of the Test Sets page that closes them without a change.',
  },
  save: {
    id: 'testStudio.testSets.save',
    defaultMessage: 'Save',
    description: 'Button of the Edit Test Set dialog of the Test Sets page that saves the changes.',
  },
  editNameLabel: {
    id: 'testStudio.testSets.editNameLabel',
    defaultMessage: 'Test Set Name',
    description: 'Label of the read-only name field of the Edit Test Set dialog of the Test Sets page.',
  },
  editDescriptionLabel: {
    id: 'testStudio.testSets.editDescriptionLabel',
    defaultMessage: 'Description',
    description: 'Label of the description field of the Edit Test Set dialog of the Test Sets page.',
  },
  editDescriptionHelp: {
    id: 'testStudio.testSets.editDescriptionHelp',
    defaultMessage: 'Optional description for this test set',
    description: 'Help under the description field of the Edit Test Set dialog of the Test Sets page.',
  },
  editDescriptionPlaceholder: {
    id: 'testStudio.testSets.editDescriptionPlaceholder',
    defaultMessage: 'Test set description',
    description: 'Placeholder of the description field of the Edit Test Set dialog of the Test Sets page.',
  },
  editClassTypeLabel: {
    id: 'testStudio.testSets.editClassTypeLabel',
    defaultMessage: 'Document Classification Type',
    description: 'Label of the document classification type drop-down of the Edit Test Set dialog of the Test Sets page.',
  },
  editClassTypeHelp: {
    id: 'testStudio.testSets.editClassTypeHelp',
    defaultMessage: 'Specify the type of documents in this test set',
    description: 'Help under the document classification type drop-down of the Edit Test Set dialog of the Test Sets page.',
  },
  deleteHeader: {
    id: 'testStudio.testSets.deleteHeader',
    defaultMessage: 'Confirm Delete',
    description: 'Heading of the dialog of the Test Sets page that asks to confirm deleting the selected test sets.',
  },
  deleteConfirmButton: {
    id: 'testStudio.testSets.deleteConfirmButton',
    defaultMessage: 'Delete',
    description: 'Button of the delete confirmation dialog of the Test Sets page that deletes the selected test sets.',
  },
  deleteQuestion: {
    id: 'testStudio.testSets.deleteQuestion',
    defaultMessage:
      '{count, plural, one {Are you sure you want to delete the following test set?} other {Are you sure you want to delete the following test sets?}}',
    description:
      'Question of the delete confirmation dialog of the Test Sets page, above the list of the selected sets. {count} is how many are selected (at least 1).',
  },
});

/** The label of a stored test-set status; one this list does not know is shown as stored. */
const STATUS_LABELS: Record<string, MessageDescriptor> = {
  QUEUED: messages.statusQueued,
  COPYING: messages.statusCopying,
  UPDATING: messages.statusUpdating,
  COMPLETED: messages.statusCompleted,
  FAILED: messages.statusFailed,
};

/** The label of a stored source; one this list does not know is shown as stored. */
const SOURCE_LABELS: Record<string, MessageDescriptor> = {
  synthetic: messages.sourceSynthetic,
  uploaded: messages.sourceUploaded,
  mixed: messages.sourceMixed,
};

/** The label of a stored label state; one this list does not know is shown as stored. */
const LABEL_STATE_LABELS: Record<string, MessageDescriptor> = {
  unlabeled: messages.labelUnlabeled,
  draft: messages.labelDraft,
  labeled: messages.labelLabeled,
};

interface TestSetItem {
  id: string;
  name: string;
  description?: string | null;
  filePattern?: string | null;
  fileCount?: number | null;
  source?: string | null;
  latestVersion?: number | null;
  activeReference?: number | null;
  labelState?: string | null;
  labelJobId?: string | null;
  labelJobStatus?: string | null;
  status?: string | null;
  createdAt: string;
  error?: string | null;
  documentClassType?: string | null;
}

/**
 * Newest first, by instant rather than by the ISO string: `isoformat()` drops the
 * fractional seconds on a whole second, so a lexicographic order puts such a set
 * after one created later in the same second. Module-level so its identity is
 * stable across renders, which is how Cloudscape matches the sorted header.
 */
const compareByCreatedAt = (a: TestSetItem, b: TestSetItem): number => new Date(a.createdAt).getTime() - new Date(b.createdAt).getTime();

/**
 * The statuses in which a set's contents are still being written. Mirrors
 * `IN_FLUX_TEST_SET_STATUSES` in the test-set resolver, plus nothing: the list is
 * closed, and everything outside it is treated as settled.
 *
 * ⚠️ The polarity is the point. Each of these surfaces used to ask `status !==
 * 'COMPLETED' && status !== 'FAILED'`, which makes an *unrecognised* status
 * in-flux — so a row that is in fact finished gets disabled (unselectable, so
 * undeletable, and no link to its detail page) and keeps the 3s poll running
 * forever. That is not hypothetical: the benchmark harness writes its own
 * `bench-*` metadata rows straight to the tracking table, said `READY`, and put
 * 22 permanently disabled rows in this table. Asking the question this way round
 * means an out-of-band writer, or a status added to the backend before this file
 * hears about it, degrades to a fully usable row rather than an inert one.
 */
export const IN_FLUX_TEST_SET_STATUSES: ReadonlySet<string> = new Set(['QUEUED', 'COPYING', 'GENERATING', 'UPDATING']);

export const isInFlux = (status?: string | null): boolean => IN_FLUX_TEST_SET_STATUSES.has(status || '');

/**
 * The part of a set's record that decides when its quality tier is requested
 * again. The estimate also reads the set's document count and stored calibration
 * curve, and a change to either alone does not re-rate the set.
 */
const labelStateKey = (ts: TestSetItem): string => `${ts.labelState ?? ''}:${ts.labelJobStatus ?? ''}`;

const TestSets = (): React.JSX.Element => {
  const intl = useIntl();
  const [testSets, setTestSets] = useState<TestSetItem[]>([]);
  const [selectedItems, setSelectedItems] = useState<TestSetItem[]>([]);
  // Importing by file pattern searches a whole bucket, so it is Admin-only.
  const { isAdmin, canWrite, loading: roleLoading } = useUserRole();
  const { formatDate, formatNumber } = useFormatters();
  const [showCreateWizard, setShowCreateWizard] = useState(false);
  const [showDeleteModal, setShowDeleteModal] = useState(false);
  const [loading, setLoading] = useState(false);
  const [initialLoading, setInitialLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  // A notice is text, or a message worded when shown: loadTestSets runs from polls set up
  // at mount, whose closure holds the intl of that first render.
  const [error, setError] = useState<Notice>('');
  const [successMessage, setSuccessMessage] = useState<Notice>('');
  const noticeText = (notice: Notice): string =>
    typeof notice === 'string'
      ? notice
      : intl.formatMessage(
          notice.message,
          notice.reasonFrom === undefined ? notice.values : { ...notice.values, reason: getErrorMessage(notice.reasonFrom, intl) },
        );
  const classTypeChoices = documentClassTypeOptions(intl);
  // Sets seen mid-update, so a completion can be announced once when it lands.
  //
  // The outcome of the asynchronous add used to be stored on the record and rendered
  // from there, which made the notice immortal: dismissing it only cleared React
  // state, so the next poll brought it back, and nothing ever deleted it. Detecting
  // the transition here matches how synthetic-generation jobs already report
  // completion — one transient message, nothing persisted, dismissal final.
  const updatingRef = React.useRef<Set<string>>(new Set());
  const [showGenerateModal, setShowGenerateModal] = useState(false);
  const [genInitial, setGenInitial] = useState<{ tab?: 'prompt' | 'config'; version?: string; className?: string }>({});
  const location = useLocation();
  const navigate = useNavigate();
  // The synthetic-data generator is an optional extension; the button is only
  // shown when it's installed (available).
  const { available: generatorAvailable, getJobStatus, listActiveJobs } = useSyntheticDataGenerator();
  const [genJobs, setGenJobs] = useState<Record<string, { name: string; status: string; message: string; testSetId?: string }>>({});
  const [addDocsMode, setAddDocsMode] = useState<AddDocumentsMode | null>(null);
  // Edit ground truth: the set whose review is being sized, as on the test set's page.
  const [effortSetId, setEffortSetId] = useState<string | null>(null);
  const [showEditModal, setShowEditModal] = useState(false);
  const [editDescription, setEditDescription] = useState('');
  const [editDocumentClassType, setEditDocumentClassType] = useState(classTypeChoices[0]);

  /**
   * The name a generation job is shown under. A job adopted without a set id or a
   * configuration version is stored with an empty name and named here, when it is
   * shown, so the name follows the language in force rather than the one that was
   * loaded when the job was adopted (the catalog arrives after the first render).
   */
  const genJobName = (name?: string): string => name || intl.formatMessage(generationMessages.unnamedJob);

  /**
   * Quality tier per test set, fetched lazily. The tier is derived from the
   * measured calibration curve by estimateReviewEffort rather than stored on the
   * set, so it cannot be asserted. One call per row; a larger list would want a
   * batch endpoint.
   */
  const [tiers, setTiers] = useState<Record<string, { tier: string; reason: string; accuracy: number | null }>>({});

  /**
   * Which sets have an estimate request in flight.
   *
   * Needed because a missing entry in `tiers` means three different things — not
   * fetched yet, not applicable (unlabeled), or fetched and no tier returned — and
   * only the last two are verdicts the column may state.
   */
  const [estimating, setEstimating] = useState<Record<string, boolean>>({});

  /**
   * The label state each set's tier was last requested for, by set id. The tier
   * effect estimates only the sets whose entry is missing or differs, so a poll
   * that returns the same sets requests nothing, and one set changing re-rates
   * that set alone. A request that fails is forgotten, so it is retried the next
   * time the list changes.
   */
  const tierRequestedForRef = React.useRef<Map<string, string>>(new Map());

  /**
   * Fetch each set's tier, keyed on the label state it was computed from. Must not
   * be called from loadTestSets, which runs on a 3s poll: that would fire one
   * estimateReviewEffort per labeled set every tick.
   */
  const loadTiers = useCallback(async (sets: TestSetItem[]) => {
    const client2 = generateClient();
    // Only labeled sets can have a tier; there is nothing to assess otherwise.
    const assessable = sets.filter((set) => set.labelState && set.labelState !== 'unlabeled');
    // Marked before the first await, so the column never has a window in which a
    // request is pending and the row looks settled.
    setEstimating((prev) => ({ ...prev, ...Object.fromEntries(assessable.map((set) => [set.id, true])) }));
    await Promise.all(
      assessable.map(async (set) => {
        try {
          const response = await client2.graphql({
            query: estimateReviewEffort,
            variables: { testSetId: set.id },
          });
          const est = response.data?.estimateReviewEffort;
          if (est?.qualityTier) {
            setTiers((prev) => ({
              ...prev,
              [set.id]: {
                tier: est.qualityTier as string,
                reason: (est.qualityTierReason as string) || '',
                accuracy: typeof est.baselineError === 'number' ? 1 - est.baselineError : null,
              },
            }));
          }
        } catch (err) {
          // A missing tier is not an error state; the column says "not assessed".
          console.debug(`No quality tier for ${set.id}:`, err);
          // Forget the request so the next change to the list retries it, unless
          // the set's label state has moved on and a newer request owns the entry.
          if (tierRequestedForRef.current.get(set.id) === labelStateKey(set)) {
            tierRequestedForRef.current.delete(set.id);
          }
        } finally {
          setEstimating((prev) => ({ ...prev, [set.id]: false }));
        }
      }),
    );
  }, []);

  /** Refresh the list; resolves to the ids the server listed, or null when the load failed. */
  const loadTestSets = async (): Promise<Set<string> | null> => {
    try {
      console.log('TestSets: Loading test sets...');
      const result = await client.graphql({ query: getTestSets });
      console.log('TestSets: GraphQL result:', result);
      const backendTestSets = result.data.getTestSets || [];

      // Announce an asynchronous update once, as it lands. The add mutation returns
      // before the copy finishes, so this transition is the only moment the outcome
      // is known — and a transient message is the whole reason nothing needs to be
      // stored on the record to be re-rendered forever.
      const wasUpdating = updatingRef.current;
      const nowUpdating = new Set<string>();
      backendTestSets.forEach((ts) => {
        if (!ts) return;
        if (ts.status === 'UPDATING') {
          nowUpdating.add(ts.id);
        } else if (wasUpdating.has(ts.id) && ts.status === 'COMPLETED') {
          setSuccessMessage({ message: messages.updatedNotice, values: { name: ts.name, count: ts.fileCount ?? 0 } });
        }
      });
      updatingRef.current = nowUpdating;

      // Upsert: merge backend data with existing UI state, deduplicating by id
      setTestSets((prevTestSets) => {
        const nonNullBackendTestSets = backendTestSets.filter((ts): ts is NonNullable<typeof ts> => ts !== null);
        const backendIds = new Set(nonNullBackendTestSets.map((ts) => ts.id));

        // Keep UI test sets that don't exist in backend (active processing)
        const uiOnlyTestSets = prevTestSets.filter((ts) => !backendIds.has(ts.id) && isInFlux(ts.status));

        // Combine backend test sets (always win) with UI-only active test sets
        return [...nonNullBackendTestSets, ...uiOnlyTestSets];
      });
      return new Set(backendTestSets.flatMap((ts) => (ts ? [ts.id] : [])));
    } catch (err) {
      console.error('TestSets: Failed to load test sets:', err);
      setError(err instanceof Error ? { message: messages.loadFailed, reasonFrom: err } : { message: messages.loadFailedUnknown });
      return null;
    } finally {
      setInitialLoading(false);
    }
  };

  // Preserve selections when testSets array changes
  React.useEffect(() => {
    if (selectedItems.length > 0) {
      const selectedIds = new Set(selectedItems.map((item) => item.id));
      const updatedSelections = testSets.filter((ts) => selectedIds.has(ts.id));
      if (updatedSelections.length !== selectedItems.length || !updatedSelections.every((item, index) => item === selectedItems[index])) {
        setSelectedItems(updatedSelections);
      }
    }
  }, [testSets]);

  React.useEffect(() => {
    loadTestSets();
  }, []);

  /**
   * Signature of the listed sets' label state. Includes labelJobStatus so a run
   * finishing re-rates the set. It only decides when the effect below runs; which
   * sets are estimated is decided per set against tierRequestedForRef, because the
   * list's order is not stable — getTestSets fetches the records with
   * BatchGetItem, which returns them in no particular order, and the resolver does
   * not sort — so this string can change on a poll that returned the same sets.
   */
  const labelStateSignature = testSets.map((ts) => `${ts.id}:${labelStateKey(ts)}`).join('|');

  React.useEffect(() => {
    const requested = tierRequestedForRef.current;
    const current = new Map(testSets.map((ts) => [ts.id, labelStateKey(ts)]));
    // Forget sets no longer listed, so one deleted and re-created is rated again.
    for (const id of Array.from(requested.keys())) {
      if (!current.has(id)) requested.delete(id);
    }
    const changed = testSets.filter((ts) => requested.get(ts.id) !== current.get(ts.id));
    changed.forEach((ts) => requested.set(ts.id, labelStateKey(ts)));
    if (changed.length > 0) loadTiers(changed);
  }, [labelStateSignature, loadTiers]);

  /**
   * Drive any labeling job that is still RUNNING. Draft labels are harvested on
   * read, so a job only advances while something polls getDraftLabelJob; the
   * list's own getTestSets poll does not harvest.
   */
  React.useEffect(() => {
    const running = testSets.filter((ts) => ts.labelJobStatus === 'RUNNING' && ts.labelJobId);
    if (running.length === 0) return undefined;

    const client2 = generateClient();
    const interval = setInterval(() => {
      running.forEach((ts) => {
        client2.graphql({ query: getDraftLabelJob, variables: { testSetId: ts.id, jobId: ts.labelJobId as string } }).catch((err) => {
          // Best-effort: a failed poll must not break the list.
          console.debug(`Could not advance labeling job for ${ts.id}:`, err);
        });
      });
    }, 5000);

    return () => clearInterval(interval);
    // Keyed on the running set ids so this re-arms when a job starts or ends,
    // not on every list refresh.
  }, [
    testSets
      .filter((ts) => ts.labelJobStatus === 'RUNNING')
      .map((ts) => ts.id)
      .join(','),
  ]);

  // Simple polling for active test sets
  React.useEffect(() => {
    const hasActiveTestSets = testSets.some((testSet) => isInFlux(testSet.status));

    if (!hasActiveTestSets) {
      console.log('No active test sets, no polling needed');
      return;
    }

    console.log('Starting polling for active test sets');
    const interval = setInterval(() => {
      console.log('Polling refresh...');
      loadTestSets();
    }, 3000);

    return () => {
      console.log('Cleaning up polling');
      clearInterval(interval);
    };
  }, [testSets]);

  // Poll in-flight synthetic-generation jobs until terminal.
  React.useEffect(() => {
    const jobIds = Object.keys(genJobs);
    if (jobIds.length === 0) return;
    const interval = setInterval(async () => {
      for (const jobId of jobIds) {
        const job = await getJobStatus(jobId);
        if (!job) continue;
        if (job.status === 'COMPLETED') {
          setGenJobs((prev) => {
            const { [jobId]: _done, ...rest } = prev;
            return rest;
          });
          setSuccessMessage(
            intl.formatMessage(generationMessages.completed, {
              name: genJobs[jobId]?.name || intl.formatMessage(generationMessages.unnamedJob),
            }),
          );
          loadTestSets();
        } else if (job.status === 'FAILED') {
          setGenJobs((prev) => {
            const { [jobId]: _failed, ...rest } = prev;
            return rest;
          });
          setError(
            intl.formatMessage(generationMessages.failed, {
              name: genJobs[jobId]?.name || intl.formatMessage(generationMessages.unnamedJob),
              reason: job.errorMessage
                ? extractGraphQLErrorMessage(job.errorMessage, intl)
                : intl.formatMessage(generationMessages.unknownError),
            }),
          );
        } else {
          setGenJobs((prev) =>
            prev[jobId]
              ? { ...prev, [jobId]: { ...prev[jobId], status: job.status, message: job.statusMessage || prev[jobId].message } }
              : prev,
          );
        }
      }
    }, 5000);
    return () => clearInterval(interval);
  }, [genJobs, getJobStatus, intl]);

  // Adopt in-flight generation jobs the page did not itself start (e.g. started
  // from Quick Start) so they show as GENERATING rows here too.
  React.useEffect(() => {
    if (!generatorAvailable) return;
    let cancelled = false;
    const adopt = async () => {
      const jobs = await listActiveJobs();
      if (cancelled || jobs.length === 0) return;
      setGenJobs((prev) => {
        const next = { ...prev };
        for (const job of jobs) {
          if (!next[job.jobId]) {
            next[job.jobId] = {
              name: job.testSetId || job.configVersion || '',
              status: job.status,
              message: job.statusMessage || '',
              testSetId: job.testSetId,
            };
          }
        }
        return next;
      });
    };
    adopt();
    const interval = setInterval(adopt, 15000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
  }, [generatorAvailable, listActiveJobs]);

  // Open the generate modal pre-filled when deep-linked (e.g. from the Schema
  // Builder "Generate test set for this class" button): ?generate=1&version=&className=
  React.useEffect(() => {
    if (roleLoading) return;
    const params = new URLSearchParams(location.search);
    if (params.get('generate') !== '1') return;
    if (canWrite) {
      const version = params.get('version') || undefined;
      const className = params.get('className') || undefined;
      setGenInitial({ tab: version ? 'config' : 'prompt', version, className });
      setShowGenerateModal(true);
    }
    params.delete('generate');
    params.delete('version');
    params.delete('className');
    navigate({ search: params.toString() }, { replace: true });
  }, [location.search, canWrite, roleLoading]);

  // Separate discovery polling for new test sets (less frequent)
  React.useEffect(() => {
    console.log('Starting discovery polling for new test sets');
    const discoveryInterval = setInterval(() => {
      console.log('Discovery polling...');
      loadTestSets();
    }, 60000); // Every 60 seconds (1 minute)

    return () => {
      console.log('Cleaning up discovery polling');
      clearInterval(discoveryInterval);
    };
  }, []); // No dependencies - always runs

  const validateDescription = (desc: string): boolean => {
    return desc.length <= 500;
  };

  const handleRefresh = async () => {
    setRefreshing(true);
    setError('');
    setSuccessMessage('');
    try {
      const result = await client.graphql({ query: getTestSets });
      setTestSets((result.data.getTestSets || []).filter((ts): ts is NonNullable<typeof ts> => ts !== null));
    } catch (err) {
      console.error('Error refreshing test sets:', err);
      const errorMessage = getErrorMessage(err, intl);
      setError(intl.formatMessage(messages.refreshFailed, { reason: errorMessage }));
    } finally {
      setRefreshing(false);
    }
  };

  const handleEditTestSet = async () => {
    const selected = selectedItems[0];
    if (!selected) {
      setError(intl.formatMessage(messages.noneSelected));
      return;
    }

    // Validate description
    if (editDescription && !validateDescription(editDescription.trim())) {
      setError(intl.formatMessage(messages.descriptionTooLong));
      return;
    }

    setLoading(true);
    try {
      const input: {
        id: string;
        description?: string;
        documentClassType?: DocumentClassType | null;
        claimLeaseMinutes?: number | null;
      } = {
        id: selected.id,
        description: editDescription.trim(),
      };

      // Add documentClassType if specified (not "Unspecified")
      if (editDocumentClassType.value) {
        input.documentClassType = editDocumentClassType.value as DocumentClassType;
      } else {
        input.documentClassType = null;
      }

      const result = await client.graphql({
        query: updateTestSet,
        variables: { input },
      });

      const updatedTestSet = result.data.updateTestSet;

      if (updatedTestSet) {
        // Update the test set in the list
        setTestSets((prev) => prev.map((ts) => (ts.id === updatedTestSet.id ? updatedTestSet : ts)));
        setSuccessMessage(intl.formatMessage(messages.updated, { name: updatedTestSet.name }));
        setError('');
        setShowEditModal(false);
        setSelectedItems([updatedTestSet]);
      } else {
        setError(intl.formatMessage(messages.updateNoData));
      }
    } catch (err) {
      console.error('Error updating test set:', err);
      const errorMessage = getErrorMessage(err, intl);
      setError(intl.formatMessage(messages.updateFailed, { reason: errorMessage }));
    } finally {
      setLoading(false);
    }
  };

  const handleDeleteTestSets = async () => {
    const testSetIds = selectedItems.map((item) => item.id);
    const deleteCount = testSetIds.length;

    setLoading(true);
    try {
      await client.graphql({
        query: deleteTestSets,
        variables: { testSetIds },
      });
      setTestSets((prev) => prev.filter((testSet) => !testSetIds.includes(testSet.id)));
      setSelectedItems([]);
      setSuccessMessage(intl.formatMessage(messages.deleted, { count: deleteCount }));
      setError('');
    } catch (err) {
      console.error('Error deleting test sets:', err);
      const reason = getErrorMessage(err, intl);
      // The server deletes each set it can and reports only the ones it refused
      // (busy) or could not finish, so the rest are already gone. Reload rather
      // than wait for a poll, which may not be running, and count what went.
      const listed = await loadTestSets();
      const deleted = listed ? testSetIds.filter((id) => !listed.has(id)).length : 0;
      setSuccessMessage('');
      setError(
        !listed
          ? intl.formatMessage(deleteMessages.outcomeUnknown, { reason })
          : deleted > 0
            ? intl.formatMessage(deleteMessages.partlyDeleted, { deleted, total: deleteCount, reason })
            : intl.formatMessage(deleteMessages.notDeleted, { reason }),
      );
    } finally {
      setLoading(false);
    }
  };

  // Suppress an optimistic gen: row once the real registered test set (same
  // id/name) shows up from getTestSets, to avoid a duplicate row.
  const realTestSetIds = new Set(testSets.map((ts) => ts.id));
  const generatingRows: TestSetItem[] = Object.entries(genJobs)
    .filter(([, j]) => !realTestSetIds.has(j.testSetId || j.name))
    .map(([jobId, j]) => ({
      id: `gen:${jobId}`,
      name: genJobName(j.name),
      status: 'GENERATING',
      createdAt: new Date().toISOString(),
    }));

  const filteredTestSets = [...generatingRows, ...testSets].filter((item) => item != null);

  /**
   * The caption of a GENERATING row: the progress its generation job last reported.
   *
   * Never the set's description. The generator reserves the set's record when the
   * job is submitted and writes a fixed provenance description into it, and a set
   * receiving generated documents keeps its own description — neither says how far
   * the job has got. A row is matched to its job by the optimistic `gen:<jobId>` id
   * or by the job's test set id.
   * When several jobs target one set, the first one found captions it.
   */
  const generationCaption = (item: TestSetItem): string => {
    const job = Object.entries(genJobs).find(([jobId, j]) => item.id === `gen:${jobId}` || item.id === (j.testSetId || j.name))?.[1];
    return job?.message || intl.formatMessage(generationMessages.generating);
  };

  /**
   * Sorting state for the table. The newest-first order the list has always
   * opened in is now the collection's default sorting state rather than a sort
   * applied to the rows, so that clicking a column header replaces it instead of
   * being overridden by it — the headers carried chevrons but no handler, so
   * every click was a no-op.
   */
  const { items: sortedTestSets, collectionProps } = useLocaleCollection(filteredTestSets, {
    sorting: { defaultState: { sortingColumn: { sortingComparator: compareByCreatedAt }, isDescending: true } },
  });

  /** The Source column's text: a known source labeled, any other as stored. */
  const sourceText = (item: TestSetItem): string => {
    const source = item.source ?? '';
    return SOURCE_LABELS[source] ? intl.formatMessage(SOURCE_LABELS[source]) : source;
  };

  /** The Labels column's text: a running or failed labeling job, else the label state, labeled or as stored. */
  const labelsText = (item: TestSetItem): string => {
    if (item.labelJobStatus === 'RUNNING') return intl.formatMessage(messages.labeling);
    if (item.labelJobStatus === 'FAILED' && item.labelState !== 'labeled') return intl.formatMessage(messages.labelingFailed);
    const state = item.labelState ?? '';
    return LABEL_STATE_LABELS[state] ? intl.formatMessage(LABEL_STATE_LABELS[state]) : state;
  };

  const columnDefinitions = [
    {
      id: 'name',
      header: intl.formatMessage(messages.columnName),
      minWidth: headerMinWidth(intl.formatMessage(messages.columnName)),
      // Linked unless the set is still being written, when the detail page would
      // read a half-copied prefix. A settled set is linked whatever its status
      // says — including FAILED, whose detail page the Actions menu already
      // reaches for any single selection, so this adds no new destination.
      cell: (item: TestSetItem) => (isInFlux(item.status) ? item.name : <Link href={testSetDetailHref(item.id)}>{item.name}</Link>),
      sortingField: 'name',
    },
    {
      id: 'id',
      header: intl.formatMessage(messages.columnId),
      minWidth: headerMinWidth(intl.formatMessage(messages.columnId)),
      cell: (item: TestSetItem) => item.id,
      sortingField: 'id',
    },
    {
      id: 'description',
      header: intl.formatMessage(messages.columnDescription),
      cell: (item: TestSetItem) => item.description || '-',
      width: 200,
      minWidth: headerMinWidth(intl.formatMessage(messages.columnDescription)),
    },
    {
      id: 'filePattern',
      header: intl.formatMessage(messages.columnFilePattern),
      minWidth: headerMinWidth(intl.formatMessage(messages.columnFilePattern)),
      cell: (item: TestSetItem) => item.filePattern,
    },
    {
      id: 'fileCount',
      header: intl.formatMessage(messages.columnFiles),
      minWidth: headerMinWidth(intl.formatMessage(messages.columnFiles)),
      cell: (item: TestSetItem) => (item.fileCount == null ? item.fileCount : formatNumber(item.fileCount)),
    },
    {
      id: 'source',
      header: intl.formatMessage(messages.columnSource),
      minWidth: headerMinWidth(intl.formatMessage(messages.columnSource)),
      cell: (item: TestSetItem) => {
        if (!item.source) {
          return '-';
        }
        const badges: Record<string, React.JSX.Element> = {
          synthetic: <Badge color="grey">{sourceText(item)}</Badge>,
          uploaded: <Badge color="blue">{sourceText(item)}</Badge>,
          mixed: <Badge color="green">{sourceText(item)}</Badge>,
        };
        return badges[item.source] || item.source;
      },
      sortingField: 'source',
      // Sorted by the label shown, in the UI's language.
      sortingComparator: compareByShownText(sourceText, intl.locale, (item) => item.source ?? ''),
    },
    {
      id: 'labelState',
      header: intl.formatMessage(messages.columnLabels),
      minWidth: headerMinWidth(intl.formatMessage(messages.columnLabels)),
      cell: (item: TestSetItem) => {
        // A running job outranks the stored labelState: it is the live one.
        if (item.labelJobStatus === 'RUNNING') {
          return <StatusIndicator type="in-progress">{labelsText(item)}</StatusIndicator>;
        }
        if (item.labelJobStatus === 'FAILED' && item.labelState !== 'labeled') {
          return <StatusIndicator type="error">{labelsText(item)}</StatusIndicator>;
        }
        const badges: Record<string, React.JSX.Element> = {
          unlabeled: <Badge color="severity-neutral">{labelsText(item)}</Badge>,
          draft: <Badge color="blue">{labelsText(item)}</Badge>,
          labeled: <Badge color="green">{labelsText(item)}</Badge>,
        };
        // Sets predating labelState were created with ground truth, so a missing
        // value must not imply they need labeling.
        return item.labelState ? badges[item.labelState] || item.labelState : '-';
      },
      sortingField: 'labelState',
      // Sorted by the text shown, in the UI's language.
      sortingComparator: compareByShownText(labelsText, intl.locale, (item) => item.labelState ?? ''),
    },
    {
      id: 'qualityTier',
      // The tier names are meaningless without the scale, and the per-row popover
      // only ever explains the row you are hovering.
      header: <LabelAccuracyLegend />,
      minWidth: headerMinWidth(intl.formatMessage(labelAccuracyLegendTrigger)),
      cell: (item: TestSetItem) => renderLabelAccuracy(tiers[item.id], item.labelState, estimating[item.id]),
    },
    {
      id: 'version',
      header: intl.formatMessage(messages.columnVersion),
      minWidth: headerMinWidth(intl.formatMessage(messages.columnVersion)),
      cell: (item: TestSetItem) => {
        if (!item.latestVersion) {
          return (
            <span style={{ color: colorTextStatusInactive }}>
              <FormattedMessage {...messages.versionDraft} />
            </span>
          );
        }
        // Shows the active reference, which is what runs score against, and notes
        // when the latest published version is ahead of it.
        const active = item.activeReference;
        const label = active
          ? intl.formatMessage(messages.versionActive, { version: active })
          : intl.formatMessage(messages.versionNoRef, { version: item.latestVersion });
        const behind =
          active && item.latestVersion > active ? intl.formatMessage(messages.versionBehind, { version: item.latestVersion }) : '';
        return (
          <span>
            <Badge color="blue">{label}</Badge>
            {behind && <span style={{ color: colorTextBodySecondary, fontSize: '0.85em' }}> {behind}</span>}
          </span>
        );
      },
      sortingField: 'activeReference',
    },
    {
      id: 'documentClassType',
      header: intl.formatMessage(messages.columnClassType),
      minWidth: headerMinWidth(intl.formatMessage(messages.columnClassType)),
      cell: (item: TestSetItem) => {
        if (!item.documentClassType) {
          return '-';
        }
        const badges: Record<string, React.JSX.Element> = {
          SINGLE_CLASS: <Badge color="blue">{documentClassTypeLabel(intl, 'SINGLE_CLASS')}</Badge>,
          MULTI_CLASS: <Badge color="green">{documentClassTypeLabel(intl, 'MULTI_CLASS')}</Badge>,
          PACKET_SPLITTING: <Badge>{documentClassTypeLabel(intl, 'PACKET_SPLITTING')}</Badge>,
        };
        return badges[item.documentClassType] || item.documentClassType;
      },
    },
    {
      id: 'status',
      header: intl.formatMessage(messages.columnStatus),
      minWidth: headerMinWidth(intl.formatMessage(messages.columnStatus)),
      cell: (item: TestSetItem) => {
        const status = item.status || '-';

        if (status === 'GENERATING') {
          return <StatusIndicator type="in-progress">{generationCaption(item)}</StatusIndicator>;
        }

        if (status === 'UPDATING') {
          return (
            <Badge color="blue">
              <FormattedMessage {...messages.updatingBadge} />
            </Badge>
          );
        }

        if (status === 'FAILED' && item.error) {
          // The whole message, one click away. It used to be cut to 15 characters with
          // the rest in a native tooltip, which turned "No files found in baseline/
          // folder within zip file" into "No files found..." — the one part that did
          // not say what was wrong. A text trigger, not a custom one: the custom
          // trigger leaves the indicator a plain span, so nothing is focusable and a
          // keyboard user can never reach the reason.
          return (
            <Popover dismissButton={false} position="top" size="large" triggerType="text" content={describeServerText(item.error, intl)}>
              <StatusIndicator type="error">
                <FormattedMessage {...messages.failedWhy} />
              </StatusIndicator>
            </Popover>
          );
        }

        return STATUS_LABELS[status] ? intl.formatMessage(STATUS_LABELS[status]) : status;
      },
    },
    {
      id: 'createdAt',
      header: intl.formatMessage(messages.columnCreated),
      minWidth: headerMinWidth(intl.formatMessage(messages.columnCreated)),
      cell: (item: TestSetItem) => formatDate(new Date(item.createdAt)),
      sortingComparator: compareByCreatedAt,
    },
  ];

  return (
    <Container
      header={
        <Header
          variant="h2"
          description={intl.formatMessage(messages.pageDescription)}
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              {/* Everything that acts on the selected set belongs in the single
                  Actions menu, not as another header button. */}
              <Button iconName="refresh" loading={refreshing} onClick={handleRefresh} ariaLabel={intl.formatMessage(messages.refresh)} />
              <ButtonDropdown
                disabled={selectedItems.length === 0 || loading}
                items={[
                  {
                    id: 'annotate',
                    text: intl.formatMessage(editGroundTruthMessages.label),
                    disabled: selectedItems.length !== 1 || !selectedItems[0]?.fileCount,
                  },
                  { id: 'browse', text: intl.formatMessage(messages.browseDocuments), disabled: selectedItems.length !== 1 },
                  {
                    // Exactly COMPLETED here, deliberately not `!isInFlux`: this
                    // mirrors the resolver's own append guard
                    // (`_begin_test_set_append` rejects anything else), so widening
                    // it would only move the refusal to a server-side error.
                    id: 'add-docs',
                    text: intl.formatMessage(messages.addDocuments),
                    disabled: selectedItems.length !== 1 || selectedItems[0]?.status !== 'COMPLETED',
                    items: [
                      { id: 'docs-processed', text: intl.formatMessage(messages.fromProcessed) },
                      {
                        id: 'docs-pattern',
                        text: intl.formatMessage(messages.fromBucket),
                        disabled: !isAdmin,
                        disabledReason: intl.formatMessage(messages.adminsOnly),
                      },
                      { id: 'docs-upload', text: intl.formatMessage(messages.fromZip) },
                    ],
                  },
                  { id: 'edit', text: intl.formatMessage(messages.editDetails), disabled: selectedItems.length !== 1 },
                  { id: 'delete', text: intl.formatMessage(messages.delete) },
                ]}
                onItemClick={({ detail }) => {
                  const selected = selectedItems[0];
                  if (detail.id === 'annotate' && selected) {
                    setEffortSetId(selected.id);
                  } else if (detail.id === 'browse' && selected) {
                    window.location.hash = testSetDetailHref(selected.id).slice(1);
                  } else if (detail.id === 'docs-processed') {
                    setError('');
                    setAddDocsMode('documents');
                  } else if (detail.id === 'docs-pattern') {
                    setError('');
                    setAddDocsMode('pattern');
                  } else if (detail.id === 'docs-upload') {
                    setError('');
                    setAddDocsMode('upload');
                  } else if (detail.id === 'edit' && selected) {
                    setEditDescription(selected.description || '');
                    setEditDocumentClassType(
                      classTypeChoices.find((opt) => opt.value === selected.documentClassType) || classTypeChoices[0],
                    );
                    setShowEditModal(true);
                  } else if (detail.id === 'delete') {
                    setShowDeleteModal(true);
                  }
                }}
              >
                <FormattedMessage {...messages.actions} />
              </ButtonDropdown>
              <Button variant="primary" iconName="add-plus" onClick={() => setShowCreateWizard(true)}>
                <FormattedMessage {...messages.createTestSet} />
              </Button>
            </SpaceBetween>
          }
        >
          <FormattedMessage {...messages.heading} values={{ count: filteredTestSets.length }} />
        </Header>
      }
    >
      {error && (
        <Alert type="error" dismissible onDismiss={() => setError('')}>
          {noticeText(error)}
        </Alert>
      )}

      {successMessage && (
        <Alert type="success" dismissible onDismiss={() => setSuccessMessage('')}>
          {noticeText(successMessage)}
        </Alert>
      )}

      <Table
        // Mounts again when a column's width changes, so a language switch takes the new language's widths.
        key={columnWidthsKey(columnDefinitions)}
        resizableColumns
        wrapLines
        columnDefinitions={columnDefinitions}
        items={sortedTestSets}
        sortingColumn={collectionProps.sortingColumn}
        sortingDescending={collectionProps.sortingDescending}
        onSortingChange={collectionProps.onSortingChange}
        selectedItems={selectedItems}
        onSelectionChange={({ detail }) => setSelectedItems(detail.selectedItems)}
        selectionType="multi"
        loading={initialLoading}
        loadingText={intl.formatMessage(messages.loading)}
        isItemDisabled={(item) => isInFlux(item.status)}
        empty={
          <Box textAlign="center" color="inherit">
            <b>
              <FormattedMessage {...messages.emptyTitle} />
            </b>
            <Box padding={{ bottom: 's' }} variant="p" color="inherit">
              <FormattedMessage {...messages.emptyBody} />
            </Box>
          </Box>
        }
      />

      {/* Creating a set goes through the wizard; adding documents to an existing
            set is a separate operation and keeps its own modals. */}
      <CreateTestSetWizard
        visible={showCreateWizard}
        onDismiss={() => setShowCreateWizard(false)}
        onCreated={(message) => {
          setSuccessMessage(message);
          setError('');
          setShowCreateWizard(false);
          loadTestSets();
        }}
        generatorAvailable={generatorAvailable}
        onGenerationStarted={(jobId, label, testSetId) => {
          setShowCreateWizard(false);
          setSuccessMessage(intl.formatMessage(generationMessages.started, { label }));
          setGenJobs((prev) => ({
            ...prev,
            [jobId]: { name: label, status: 'GENERATING', message: intl.formatMessage(generationMessages.starting), testSetId },
          }));
        }}
      />

      {/* Edit ground truth sizes the review first, the same as on the test set's page. */}
      <ReviewEffortModal
        visible={effortSetId !== null}
        testSetId={effortSetId ?? ''}
        onDismiss={() => setEffortSetId(null)}
        onContinue={() => {
          const id = effortSetId ?? '';
          setEffortSetId(null);
          window.location.hash = testSetAnnotateHref(id).slice(1);
        }}
        onReviewDocuments={() => {
          const id = effortSetId ?? '';
          setEffortSetId(null);
          window.location.hash = testSetReviewedHref(id).slice(1);
        }}
      />

      <AddDocumentsModals
        testSet={selectedItems[0] ?? null}
        mode={addDocsMode}
        onDismiss={() => setAddDocsMode(null)}
        onSubmitted={({ message, testSet }) => {
          setAddDocsMode(null);
          setError('');
          setSuccessMessage(message);
          setTestSets((prev) => prev.map((ts) => (ts.id === testSet.id ? { ...ts, ...testSet } : ts)));
        }}
      />

      <Modal
        visible={showEditModal}
        onDismiss={() => {
          setShowEditModal(false);
          setError('');
        }}
        header={intl.formatMessage(messages.editHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button
                variant="link"
                onClick={() => {
                  setShowEditModal(false);
                  setError('');
                }}
              >
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button variant="primary" loading={loading} onClick={handleEditTestSet}>
                <FormattedMessage {...messages.save} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          {error && <Alert type="error">{noticeText(error)}</Alert>}

          <FormField label={intl.formatMessage(messages.editNameLabel)}>
            <Input value={selectedItems[0]?.name || ''} disabled />
          </FormField>

          <FormField
            label={intl.formatMessage(messages.editDescriptionLabel)}
            description={intl.formatMessage(messages.editDescriptionHelp)}
            errorText={editDescription && !validateDescription(editDescription) ? intl.formatMessage(messages.descriptionTooLong) : ''}
          >
            <Input
              value={editDescription}
              onChange={({ detail }) => setEditDescription(detail.value)}
              placeholder={intl.formatMessage(messages.editDescriptionPlaceholder)}
              invalid={!!editDescription && !validateDescription(editDescription)}
            />
          </FormField>

          <FormField label={intl.formatMessage(messages.editClassTypeLabel)} description={intl.formatMessage(messages.editClassTypeHelp)}>
            <Select
              selectedOption={classTypeChoices.find((opt) => opt.value === editDocumentClassType.value) ?? editDocumentClassType}
              onChange={({ detail }) => setEditDocumentClassType(detail.selectedOption)}
              options={classTypeChoices}
            />
          </FormField>
        </SpaceBetween>
      </Modal>

      <Modal
        visible={showDeleteModal}
        onDismiss={() => setShowDeleteModal(false)}
        header={intl.formatMessage(messages.deleteHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowDeleteModal(false)}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button
                variant="primary"
                loading={loading}
                onClick={() => {
                  handleDeleteTestSets();
                  setShowDeleteModal(false);
                }}
              >
                <FormattedMessage {...messages.deleteConfirmButton} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <Box>
          <div>
            <FormattedMessage {...messages.deleteQuestion} values={{ count: selectedItems.length }} />
          </div>
          <ul style={{ marginTop: '10px' }}>
            {selectedItems.map((item) => (
              <li key={item.id}>
                <strong>{item.name}</strong>
                {item.filePattern && ` (${item.filePattern})`}
              </li>
            ))}
          </ul>
        </Box>
      </Modal>

      <GenerateSyntheticDataModal
        visible={showGenerateModal}
        initialTab={genInitial.tab}
        initialVersion={genInitial.version}
        initialClassName={genInitial.className}
        onDismiss={() => {
          setShowGenerateModal(false);
          setGenInitial({});
        }}
        onStarted={(jobId, label, testSetId) => {
          setShowGenerateModal(false);
          setGenInitial({});
          setSuccessMessage(intl.formatMessage(generationMessages.started, { label }));
          setGenJobs((prev) => ({
            ...prev,
            [jobId]: { name: label, status: 'GENERATING', message: intl.formatMessage(generationMessages.starting), testSetId },
          }));
        }}
      />
    </Container>
  );
};

export default TestSets;
