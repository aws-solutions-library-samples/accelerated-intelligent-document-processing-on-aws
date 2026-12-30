// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/* eslint-disable @typescript-eslint/no-explicit-any, react/no-array-index-key */

/**
 * Multi-Document Discovery Panel
 *
 * Enables users to discover document classes from a collection of documents.
 * Supports two input modes:
 *   1. S3 Path — point to an existing S3 prefix with documents
 *   2. Zip Upload — upload a zip file of documents
 *
 * The backend pipeline: Embed → Cluster → Analyze → Save
 * discovers document types, generates JSON Schemas, and saves to config.
 */

import React, { useState, useEffect, useCallback } from 'react';
import {
  Button,
  Container,
  Header,
  SpaceBetween,
  FormField,
  StatusIndicator,
  Alert,
  Input,
  Table,
  Box,
  ColumnLayout,
  Select,
  ExpandableSection,
  Badge,
  Link,
  Tiles,
  RadioGroup,
  TextContent,
  TextFilter,
  Pagination,
  CollectionPreferences,
} from '@cloudscape-design/components';
import type { SelectProps } from '@cloudscape-design/components';
import { generateClient } from '../../api/client-shim';
import { uploadDiscoveryZip } from '../../api/discovery-zip-upload';

import { startMultiDocDiscovery, listDiscoveryJobs, deleteDiscoveryJob } from '../../graphql/generated';
import { useNavigate } from 'react-router';
import { DISCOVERY_JOB_PATH } from '../../routes/constants';
import useSettingsContext from '../../contexts/settings';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import { formatSaid, say, saidOfError, type Said } from './localizedText';
import { isReplaceOnActive, replaceGuardMessages } from './replaceGuard';
import { pipelineStepLabel } from './pipelineSteps';
import { DEFAULT_TIME_RANGE, timeRangeOptions } from './timeRanges';
import { sortJobs } from './sortJobs';
import { formatConfigVersionLink } from '../test-studio/utils/configVersionUtils';
import type { ConfigVersion } from '../test-studio/utils/configVersionUtils';
import CreateConfigProfileModal from '../common/CreateConfigProfileModal';
import { useFormatters } from '../../i18n/format';
import { FormattedMessage, defineMessages, useIntl, type IntlShape, type MessageTag, type NoMessageValues } from 'react-intl';
import useUserRole from '../../hooks/use-user-role';
import { describeServerText, UiError } from '../../hooks/utils/graphql-error';
import { useProfileCreateAbility } from '../common/profileCreateScope';
import { writableProfileMessages, writableProfileOptions } from './writableProfiles';
import { ownDiscoveryUploadFolder, ownUploadFolderMessages, prefixForBucket } from './ownUploadFolder';

const client = generateClient();

const messages = defineMessages<{
  loadJobsFailed: NoMessageValues;
  selectProfile: NoMessageValues;
  defaultReadOnly: NoMessageValues;
  selectBucketAndPrefix: NoMessageValues;
  startFailed: NoMessageValues;
  deleteFailed: { readonly message: string };
  bucketDiscovery: NoMessageValues;
  bucketTestSet: NoMessageValues;
  bucketInput: NoMessageValues;
  durationSeconds: { readonly seconds: number };
  durationMinutes: { readonly minutes: number; readonly seconds: number };
  statusCompleted: NoMessageValues;
  statusFailed: NoMessageValues;
  statusQueued: NoMessageValues;
  statusPreparing: NoMessageValues;
  statusEmbedding: NoMessageValues;
  statusClustering: NoMessageValues;
  statusAnalyzing: NoMessageValues;
  sourceDocuments: { readonly count: number };
  sourceFallback: NoMessageValues;
  discoveryCompleted: NoMessageValues;
  moreClasses: { readonly count: number };
  clustersFailed: { readonly count: number };
  unknownError: NoMessageValues;
  showErrorDetails: NoMessageValues;
  waitingInQueue: NoMessageValues;
  columnSource: NoMessageValues;
  columnStatus: NoMessageValues;
  columnCurrentStep: NoMessageValues;
  columnDocuments: NoMessageValues;
  columnClusters: NoMessageValues;
  columnConfigProfile: NoMessageValues;
  columnCreated: NoMessageValues;
  columnDuration: NoMessageValues;
  columnResult: NoMessageValues;
  columnJobId: NoMessageValues;
  importantNoticeHeader: NoMessageValues;
  importantNotice: NoMessageValues;
  intro: { readonly strong: MessageTag };
  startHeader: NoMessageValues;
  startDescription: NoMessageValues;
  profileLabel: NoMessageValues;
  profileDescriptionAdmin: NoMessageValues;
  profilePlaceholder: NoMessageValues;
  profilesLoading: NoMessageValues;
  createProfile: NoMessageValues;
  defaultProfileReadOnly: { readonly strong: MessageTag };
  saveModeLabel: NoMessageValues;
  saveModeDescription: NoMessageValues;
  saveModeAdd: NoMessageValues;
  saveModeAddDescription: NoMessageValues;
  saveModeReplace: NoMessageValues;
  saveModeReplaceDescription: NoMessageValues;
  replaceWarning: { readonly profile: string; readonly strong: MessageTag };
  documentSourceLabel: NoMessageValues;
  sourceS3Path: NoMessageValues;
  sourceS3PathDescription: NoMessageValues;
  sourceZip: NoMessageValues;
  sourceZipDescription: NoMessageValues;
  bucketLabel: NoMessageValues;
  bucketDescription: NoMessageValues;
  bucketPlaceholder: NoMessageValues;
  prefixLabel: NoMessageValues;
  prefixDescription: NoMessageValues;
  zipLabel: NoMessageValues;
  zipDescription: NoMessageValues;
  zipBadge: { readonly name: string; readonly size: string };
  uploading: NoMessageValues;
  starting: NoMessageValues;
  startDiscovery: NoMessageValues;
  loadingJobs: NoMessageValues;
  filterPlaceholder: NoMessageValues;
  emptyTitle: NoMessageValues;
  emptyFiltered: NoMessageValues;
  emptyNoJobs: NoMessageValues;
  refreshJobs: NoMessageValues;
  deleteJobs: NoMessageValues;
  jobsHeader: NoMessageValues;
  preferencesTitle: NoMessageValues;
  confirm: NoMessageValues;
  cancel: NoMessageValues;
  pageSizeTitle: NoMessageValues;
  pageSizeOption: { readonly count: number };
  visibleColumnsTitle: NoMessageValues;
  jobProperties: NoMessageValues;
  createProfileInfo: NoMessageValues;
}>({
  loadJobsFailed: {
    id: 'discovery.multiDoc.loadJobsFailed',
    defaultMessage: 'Failed to load discovery jobs',
    description: 'Error shown above the Multiple Documents tab of Discovery when the list of discovery jobs cannot be loaded.',
  },
  selectProfile: {
    id: 'discovery.multiDoc.selectProfile',
    defaultMessage: 'Please select a configuration profile',
    description:
      'Error shown on the Multiple Documents tab of Discovery when Start Discovery is used before a configuration profile is chosen.',
  },
  defaultReadOnly: {
    id: 'discovery.multiDoc.defaultReadOnly',
    defaultMessage: 'The "default" configuration profile is read-only. Create a new profile to save the discovered schema.',
    description:
      'Error shown on the Multiple Documents tab of Discovery when Start Discovery is used with the built-in configuration profile named default, which cannot be changed. "default" is the profile name as stored.',
  },
  selectBucketAndPrefix: {
    id: 'discovery.multiDoc.selectBucketAndPrefix',
    defaultMessage: 'Please select a bucket and provide a prefix',
    description:
      'Error shown on the Multiple Documents tab of Discovery when the S3 Path source is used with no bucket and no folder prefix.',
  },
  startFailed: {
    id: 'discovery.multiDoc.startFailed',
    defaultMessage: 'Failed to start discovery',
    description: 'Error shown on the Multiple Documents tab of Discovery when starting the discovery fails and the server gave no reason.',
  },
  deleteFailed: {
    id: 'discovery.multiDoc.deleteFailed',
    defaultMessage: 'Failed to delete jobs: {message}',
    description:
      'Error shown on the Multiple Documents tab of Discovery when deleting the selected jobs fails. {message} is the reason given by the server, shown as received.',
  },
  bucketDiscovery: {
    id: 'discovery.multiDoc.bucketDiscovery',
    defaultMessage: 'Discovery Bucket',
    description: 'Option of the Source Bucket drop-down: the storage bucket Discovery uploads go to. The bucket name is shown under it.',
  },
  bucketTestSet: {
    id: 'discovery.multiDoc.bucketTestSet',
    defaultMessage: 'Test Set Bucket',
    description: 'Option of the Source Bucket drop-down: the storage bucket of Test Studio test sets. The bucket name is shown under it.',
  },
  bucketInput: {
    id: 'discovery.multiDoc.bucketInput',
    defaultMessage: 'Input Bucket',
    description:
      'Option of the Source Bucket drop-down: the storage bucket where documents to process are uploaded. The bucket name is shown under it.',
  },
  durationSeconds: {
    id: 'discovery.multiDoc.durationSeconds',
    defaultMessage: '{seconds}s',
    description:
      'A duration under one minute in the Duration column of the multi-document jobs table. {seconds} is the number of seconds; "s" abbreviates seconds.',
  },
  durationMinutes: {
    id: 'discovery.multiDoc.durationMinutes',
    defaultMessage: '{minutes}m {seconds}s',
    description:
      'A duration of one minute or more in the Duration column of the multi-document jobs table. {minutes} and {seconds} are whole numbers; "m" abbreviates minutes and "s" seconds.',
  },
  statusCompleted: {
    id: 'discovery.multiDoc.statusCompleted',
    defaultMessage: 'Completed',
    description: 'Status of a multi-document discovery job in the Status column of the jobs table: the job finished.',
  },
  statusFailed: {
    id: 'discovery.multiDoc.statusFailed',
    defaultMessage: 'Failed',
    description: 'Status of a multi-document discovery job in the Status column of the jobs table, and its Current Step: the job failed.',
  },
  statusQueued: {
    id: 'discovery.multiDoc.statusQueued',
    defaultMessage: 'Queued',
    description: 'Status of a multi-document discovery job in the Status column of the jobs table: the job is waiting to start.',
  },
  statusPreparing: {
    id: 'discovery.multiDoc.statusPreparing',
    defaultMessage: 'PREPARING',
    description:
      'Status PREPARING as stored, shown in the Status column of the multi-document jobs table while the job lists its documents. English shows the stored value; a translation may spell it out.',
  },
  statusEmbedding: {
    id: 'discovery.multiDoc.statusEmbedding',
    defaultMessage: 'EMBEDDING',
    description:
      'Status EMBEDDING as stored, shown in the Status column of the multi-document jobs table while the job computes embeddings. English shows the stored value; a translation may spell it out.',
  },
  statusClustering: {
    id: 'discovery.multiDoc.statusClustering',
    defaultMessage: 'CLUSTERING',
    description:
      'Status CLUSTERING as stored, shown in the Status column of the multi-document jobs table while the job groups similar documents. English shows the stored value; a translation may spell it out.',
  },
  statusAnalyzing: {
    id: 'discovery.multiDoc.statusAnalyzing',
    defaultMessage: 'ANALYZING',
    description:
      'Status ANALYZING as stored, shown in the Status column of the multi-document jobs table while the job analyzes the clusters. English shows the stored value; a translation may spell it out.',
  },
  sourceDocuments: {
    id: 'discovery.multiDoc.sourceDocuments',
    defaultMessage: '{count, plural, one {# document} other {# documents}}',
    description:
      'Source of a multi-document discovery job that has no folder path, in the Source column of the jobs table. {count} is the number of documents analyzed.',
  },
  sourceFallback: {
    id: 'discovery.multiDoc.sourceFallback',
    defaultMessage: 'Multi-doc discovery',
    description:
      'Source of a multi-document discovery job that has neither a folder path nor a document count, in the Source column of the jobs table.',
  },
  discoveryCompleted: {
    id: 'discovery.multiDoc.discoveryCompleted',
    defaultMessage: 'Discovery completed',
    description: 'Text in the Result column of the multi-document jobs table for a finished job that found no class.',
  },
  moreClasses: {
    id: 'discovery.multiDoc.moreClasses',
    defaultMessage: '+{count} more',
    description:
      'Badge in the Result column of the multi-document jobs table after the first five class names. {count} is the number of further classes found.',
  },
  clustersFailed: {
    id: 'discovery.multiDoc.clustersFailed',
    defaultMessage: '{count, plural, one {# cluster failed} other {# clusters failed}}',
    description:
      'Text in the Result column of the multi-document jobs table. {count} is the number of clusters of similar documents the analysis could not turn into a class.',
  },
  unknownError: {
    id: 'discovery.multiDoc.unknownError',
    defaultMessage: 'Unknown error',
    description: 'Error text in the Result column of the multi-document jobs table for a failed job that gave no reason.',
  },
  showErrorDetails: {
    id: 'discovery.multiDoc.showErrorDetails',
    defaultMessage: 'Show error details',
    description:
      'Header of the collapsed section in the Result column of the multi-document jobs table that holds the error of a failed job.',
  },
  waitingInQueue: {
    id: 'discovery.multiDoc.waitingInQueue',
    defaultMessage: 'Waiting in queue...',
    description: 'Text in the Result column of the multi-document jobs table for a queued job that has not started.',
  },
  columnSource: {
    id: 'discovery.multiDoc.columnSource',
    defaultMessage: 'Source',
    description:
      'Column header of the multi-document jobs table: where the documents come from. Also its entry in the visible-columns preferences.',
  },
  columnStatus: {
    id: 'discovery.multiDoc.columnStatus',
    defaultMessage: 'Status',
    description:
      'Column header of the multi-document jobs table: the status of the job. Also its entry in the visible-columns preferences.',
  },
  columnCurrentStep: {
    id: 'discovery.multiDoc.columnCurrentStep',
    defaultMessage: 'Current Step',
    description:
      'Column header of the multi-document jobs table: the pipeline step the job is in. Also its entry in the visible-columns preferences.',
  },
  columnDocuments: {
    id: 'discovery.multiDoc.columnDocuments',
    defaultMessage: 'Documents',
    description:
      'Column header of the multi-document jobs table: the number of documents analyzed. Also its entry in the visible-columns preferences.',
  },
  columnClusters: {
    id: 'discovery.multiDoc.columnClusters',
    defaultMessage: 'Clusters',
    description:
      'Column header of the multi-document jobs table: the number of groups of similar documents found. Also its entry in the visible-columns preferences.',
  },
  columnConfigProfile: {
    id: 'discovery.multiDoc.columnConfigProfile',
    defaultMessage: 'Config Profile',
    description:
      'Column header of the multi-document jobs table: the configuration profile the job saves into. Also its entry in the visible-columns preferences.',
  },
  columnCreated: {
    id: 'discovery.multiDoc.columnCreated',
    defaultMessage: 'Created',
    description:
      'Column header of the multi-document jobs table: when the job was created. Also its entry in the visible-columns preferences.',
  },
  columnDuration: {
    id: 'discovery.multiDoc.columnDuration',
    defaultMessage: 'Duration',
    description: 'Column header of the multi-document jobs table: how long the job ran. Also its entry in the visible-columns preferences.',
  },
  columnResult: {
    id: 'discovery.multiDoc.columnResult',
    defaultMessage: 'Result',
    description:
      'Column header of the multi-document jobs table: the classes found or the error. Also its entry in the visible-columns preferences.',
  },
  columnJobId: {
    id: 'discovery.multiDoc.columnJobId',
    defaultMessage: 'Job ID',
    description:
      'Column header of the multi-document jobs table: the identifier of the job. Also its entry in the visible-columns preferences.',
  },
  importantNoticeHeader: {
    id: 'discovery.multiDoc.importantNoticeHeader',
    defaultMessage: 'Important Notice',
    description: 'Header of the warning at the top of the Multiple Documents tab of Discovery.',
  },
  importantNotice: {
    id: 'discovery.multiDoc.importantNotice',
    defaultMessage:
      'Use the Discovery feature in non-production environments to discover class models from documents and images. Discovery creates a starting point, not a final class model config. Be sure to inspect, test and refine the generated custom class configuration before exporting it to production.',
    description: 'Body of the warning at the top of the Multiple Documents tab of Discovery.',
  },
  intro: {
    id: 'discovery.multiDoc.intro',
    defaultMessage:
      'Upload a collection of single-class documents (PDF, PNG, JPG, TIFF) — each document should contain only one document type (not multi-section packets). The system will use AI to automatically identify document types by clustering similar documents together, then generate a JSON Schema for each discovered class. You can provide documents via an S3 path or upload a zip file.<strong> Requires at least 2 documents per expected class</strong> — clusters with fewer than 2 documents are filtered as noise.',
    description:
      'Introduction paragraph of the Multiple Documents tab of Discovery. The sentence about the minimum number of documents per class is shown in bold, with its leading space inside the bold part. PDF, PNG, JPG and TIFF are file formats; JSON Schema is a standard.',
  },
  startHeader: {
    id: 'discovery.multiDoc.startHeader',
    defaultMessage: 'Start Multi-Document Discovery',
    description: 'Heading of the form that starts a multi-document discovery.',
  },
  startDescription: {
    id: 'discovery.multiDoc.startDescription',
    defaultMessage:
      'Automatically discover document classes from a collection of documents. The pipeline will embed, cluster, and analyze your documents to generate JSON Schemas for each document type.',
    description: 'Description under the heading of the form that starts a multi-document discovery. JSON Schema is a standard.',
  },
  profileLabel: {
    id: 'discovery.multiDoc.profileLabel',
    defaultMessage: 'Configuration Profile',
    description: 'Label of the drop-down where the user picks the configuration profile the discovered classes are saved into.',
  },
  profileDescriptionAdmin: {
    id: 'discovery.multiDoc.profileDescriptionAdmin',
    defaultMessage: 'Discovered classes will be saved to this configuration profile, or create a new one',
    description: 'Help text of the configuration profile drop-down on the Multiple Documents tab, shown to an Admin.',
  },
  profilePlaceholder: {
    id: 'discovery.multiDoc.profilePlaceholder',
    defaultMessage: 'Select a configuration profile',
    description: 'Placeholder of the configuration profile drop-down on the Multiple Documents tab.',
  },
  profilesLoading: {
    id: 'discovery.multiDoc.profilesLoading',
    defaultMessage: 'Loading profiles...',
    description: 'Loading text of the configuration profile drop-down on the Multiple Documents tab.',
  },
  createProfile: {
    id: 'discovery.multiDoc.createProfile',
    defaultMessage: 'Create profile',
    description:
      'Button beside the configuration profile drop-down on the Multiple Documents tab that opens the dialog to create a new profile.',
  },
  defaultProfileReadOnly: {
    id: 'discovery.multiDoc.defaultProfileReadOnly',
    defaultMessage:
      'The <strong>default</strong> configuration profile is read-only and cannot be overwritten by discovery. Click <strong>Create profile</strong> to save the discovered schema to a new configuration profile (it will be seeded from <strong>default</strong>).',
    description:
      'Warning shown on the Multiple Documents tab when the built-in configuration profile named default is selected. "default" is the profile name as stored; "Create profile" names the button beside the drop-down. Both are shown in bold.',
  },
  saveModeLabel: {
    id: 'discovery.multiDoc.saveModeLabel',
    defaultMessage: 'Save mode',
    description:
      'Label of the choice, on the Multiple Documents tab, between adding the discovered classes to the profile and replacing its schema.',
  },
  saveModeDescription: {
    id: 'discovery.multiDoc.saveModeDescription',
    defaultMessage: "Choose whether discovered classes are added to the profile's existing schema or replace it",
    description: 'Help text of the Save mode choice on the Multiple Documents tab.',
  },
  saveModeAdd: {
    id: 'discovery.multiDoc.saveModeAdd',
    defaultMessage: 'Add to existing schema',
    description: "Save mode option on the Multiple Documents tab: keep the profile's classes and add the discovered ones.",
  },
  saveModeAddDescription: {
    id: 'discovery.multiDoc.saveModeAddDescription',
    defaultMessage: 'Keep the existing document classes and add/update discovered ones (classes with the same name are overwritten).',
    description: 'Explanation of the Add to existing schema save mode on the Multiple Documents tab.',
  },
  saveModeReplace: {
    id: 'discovery.multiDoc.saveModeReplace',
    defaultMessage: 'Replace existing schema',
    description: "Save mode option on the Multiple Documents tab: remove the profile's classes first and save only the discovered ones.",
  },
  saveModeReplaceDescription: {
    id: 'discovery.multiDoc.saveModeReplaceDescription',
    defaultMessage: 'Remove all existing document classes in the selected profile, then save only the newly discovered ones.',
    description: 'Explanation of the Replace existing schema save mode on the Multiple Documents tab.',
  },
  replaceWarning: {
    id: 'discovery.multiDoc.replaceWarning',
    defaultMessage:
      'Replace mode removes all existing document classes in profile <strong>{profile}</strong> <strong>immediately, before discovery runs</strong>, then saves the newly discovered schema. If discovery fails, the profile is left with no classes. This cannot be undone — consider creating a new profile instead.',
    description:
      'Warning shown on the Multiple Documents tab when Replace existing schema is chosen. {profile} is the name of the selected configuration profile, shown as stored, in bold; the second bold phrase stresses when the classes are removed.',
  },
  documentSourceLabel: {
    id: 'discovery.multiDoc.documentSourceLabel',
    defaultMessage: 'Document Source',
    description: 'Label of the choice between documents already in S3 and a zip upload, on the Multiple Documents tab.',
  },
  sourceS3Path: {
    id: 'discovery.multiDoc.sourceS3Path',
    defaultMessage: 'S3 Path',
    description: 'Document source option: the documents are already in an S3 storage bucket.',
  },
  sourceS3PathDescription: {
    id: 'discovery.multiDoc.sourceS3PathDescription',
    defaultMessage: 'Point to documents already in S3',
    description: 'Explanation of the S3 Path document source option.',
  },
  sourceZip: {
    id: 'discovery.multiDoc.sourceZip',
    defaultMessage: 'Zip Upload',
    description: 'Document source option: the user uploads a zip file of documents.',
  },
  sourceZipDescription: {
    id: 'discovery.multiDoc.sourceZipDescription',
    defaultMessage: 'Upload a zip file of documents',
    description: 'Explanation of the Zip Upload document source option.',
  },
  bucketLabel: {
    id: 'discovery.multiDoc.bucketLabel',
    defaultMessage: 'Source Bucket',
    description: 'Label of the drop-down that picks the S3 storage bucket holding the documents.',
  },
  bucketDescription: {
    id: 'discovery.multiDoc.bucketDescription',
    defaultMessage: 'Select the bucket containing your documents',
    description: 'Help text of the Source Bucket drop-down.',
  },
  bucketPlaceholder: {
    id: 'discovery.multiDoc.bucketPlaceholder',
    defaultMessage: 'Select a bucket',
    description: 'Placeholder of the Source Bucket drop-down.',
  },
  prefixLabel: {
    id: 'discovery.multiDoc.prefixLabel',
    defaultMessage: 'S3 Prefix',
    description: 'Label of the field for the folder path (S3 key prefix) that holds the documents.',
  },
  prefixDescription: {
    id: 'discovery.multiDoc.prefixDescription',
    defaultMessage: 'Folder prefix containing documents',
    description: 'Help text of the S3 Prefix field.',
  },
  zipLabel: {
    id: 'discovery.multiDoc.zipLabel',
    defaultMessage: 'Document Zip File',
    description: 'Label of the file picker for the zip file of documents.',
  },
  zipDescription: {
    id: 'discovery.multiDoc.zipDescription',
    defaultMessage: 'Upload a .zip containing PDF, PNG, JPG, TIFF, or WebP files (max 500 documents)',
    description: 'Help text of the zip file picker. .zip, PDF, PNG, JPG, TIFF and WebP are file formats.',
  },
  zipBadge: {
    id: 'discovery.multiDoc.zipBadge',
    defaultMessage: '{name} ({size} MB)',
    description:
      'Badge beside the zip file picker. {name} is the name of the file chosen, shown as it is; {size} is its size in megabytes, already formatted for the language.',
  },
  uploading: {
    id: 'discovery.multiDoc.uploading',
    defaultMessage: 'Uploading...',
    description: 'Label of the Start Discovery button while the zip file is uploaded.',
  },
  starting: {
    id: 'discovery.multiDoc.starting',
    defaultMessage: 'Starting...',
    description: 'Label of the Start Discovery button while the discovery is being started.',
  },
  startDiscovery: {
    id: 'discovery.multiDoc.startDiscovery',
    defaultMessage: '🔍 Start Discovery',
    description: 'Label of the button that starts the multi-document discovery. Starts with a magnifying glass emoji.',
  },
  loadingJobs: {
    id: 'discovery.multiDoc.loadingJobs',
    defaultMessage: 'Loading discovery jobs...',
    description: 'Loading text of the multi-document jobs table.',
  },
  filterPlaceholder: {
    id: 'discovery.multiDoc.filterPlaceholder',
    defaultMessage: 'Find discovery jobs',
    description: 'Placeholder of the search box above the multi-document jobs table.',
  },
  emptyTitle: {
    id: 'discovery.multiDoc.emptyTitle',
    defaultMessage: 'No multi-document discovery jobs found',
    description: 'Title of the empty state of the multi-document jobs table.',
  },
  emptyFiltered: {
    id: 'discovery.multiDoc.emptyFiltered',
    defaultMessage: 'No jobs match the current filter.',
    description: 'Text of the empty state of the multi-document jobs table when a search text or time range hides every job.',
  },
  emptyNoJobs: {
    id: 'discovery.multiDoc.emptyNoJobs',
    defaultMessage: 'Start a discovery above to automatically find document classes in your collection.',
    description: 'Text of the empty state of the multi-document jobs table when there is no job at all.',
  },
  refreshJobs: {
    id: 'discovery.multiDoc.refreshJobs',
    defaultMessage: 'Refresh discovery jobs',
    description: 'Accessible name of the icon button that reloads the multi-document jobs table.',
  },
  deleteJobs: {
    id: 'discovery.multiDoc.deleteJobs',
    defaultMessage: 'Delete selected discovery jobs',
    description: 'Accessible name of the icon button that deletes the jobs selected in the multi-document jobs table.',
  },
  jobsHeader: {
    id: 'discovery.multiDoc.jobsHeader',
    defaultMessage: 'Multi-Document Discovery Jobs',
    description: 'Heading of the multi-document jobs table, followed by the number of jobs listed.',
  },
  preferencesTitle: {
    id: 'discovery.multiDoc.preferencesTitle',
    defaultMessage: 'Preferences',
    description: 'Title of the table preferences dialog of the multi-document jobs table.',
  },
  confirm: {
    id: 'discovery.multiDoc.confirm',
    defaultMessage: 'Confirm',
    description: 'Confirm button of the table preferences dialog of the multi-document jobs table.',
  },
  cancel: {
    id: 'discovery.multiDoc.cancel',
    defaultMessage: 'Cancel',
    description: 'Cancel button of the table preferences dialog of the multi-document jobs table.',
  },
  pageSizeTitle: {
    id: 'discovery.multiDoc.pageSizeTitle',
    defaultMessage: 'Page size',
    description: 'Title of the page size choice in the table preferences dialog of the multi-document jobs table.',
  },
  pageSizeOption: {
    id: 'discovery.multiDoc.pageSizeOption',
    defaultMessage: '{count, plural, one {# job} other {# jobs}}',
    description:
      'Page size option in the table preferences dialog of the multi-document jobs table. {count} is the number of jobs per page.',
  },
  visibleColumnsTitle: {
    id: 'discovery.multiDoc.visibleColumnsTitle',
    defaultMessage: 'Visible columns',
    description: 'Title of the visible columns choice in the table preferences dialog of the multi-document jobs table.',
  },
  jobProperties: {
    id: 'discovery.multiDoc.jobProperties',
    defaultMessage: 'Job properties',
    description: 'Name of the group of columns in the visible columns choice of the multi-document jobs table.',
  },
  createProfileInfo: {
    id: 'discovery.multiDoc.createProfileInfo',
    defaultMessage:
      'Creates a new configuration profile that inherits its settings and document classes from the selected source profile. Discovered schema will then be saved to this new profile.',
    description: 'Explanation at the top of the Create profile dialog opened from the Multiple Documents tab.',
  },
});

/** The statuses whose label the table translates; any other value the server sends is shown as stored. */
const STATUS_MESSAGE_KEYS = {
  COMPLETED: 'statusCompleted',
  FAILED: 'statusFailed',
  QUEUED: 'statusQueued',
  PREPARING: 'statusPreparing',
  EMBEDDING: 'statusEmbedding',
  CLUSTERING: 'statusClustering',
  ANALYZING: 'statusAnalyzing',
} as const;

const bold = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

interface MultiDocJob {
  jobId: string;
  status: string;
  createdAt?: string;
  updatedAt?: string;
  errorMessage?: string;
  version?: string;
  jobType?: string;
  currentStep?: string;
  totalDocuments?: number;
  clustersFound?: number;
  discoveredClasses?: string;
  reflectionReport?: string;
  documentKey?: string;
}

interface DiscoveredClass {
  cluster_id: number;
  classification: string;
  json_schema: Record<string, unknown>;
  document_count: number;
  sample_doc_ids?: string[];
  error?: string;
}

/**
 * Parse an ISO timestamp, normalizing timezone.
 * Backend timestamps may or may not have a Z suffix — treat all as UTC.
 */
function parseUtcTimestamp(ts?: string): Date | null {
  if (!ts) return null;
  const hasTimezone = /[Zz]$|[+-]\d{2}:\d{2}$|[+-]\d{4}$|[+-]\d{2}$/.test(ts);
  const normalized = hasTimezone ? ts : `${ts}Z`;
  const d = new Date(normalized);
  return isNaN(d.getTime()) ? null : d;
}

function formatElapsed(intl: IntlShape, startStr?: string, endStr?: string): string {
  const start = parseUtcTimestamp(startStr);
  if (!start) return '—';
  const end = endStr ? parseUtcTimestamp(endStr) : new Date();
  if (!end) return '—';
  const diffMs = end.getTime() - start.getTime();
  const secs = Math.max(0, Math.floor(diffMs / 1000));
  if (secs < 60) return intl.formatMessage(messages.durationSeconds, { seconds: secs });
  const mins = Math.floor(secs / 60);
  const remainSecs = secs % 60;
  return intl.formatMessage(messages.durationMinutes, { minutes: mins, seconds: remainSecs });
}

function parseDiscoveredClasses(json?: string): DiscoveredClass[] {
  if (!json) return [];
  try {
    return JSON.parse(json);
  } catch {
    return [];
  }
}

// Build bucket options from settings
const getBucketOptions = (settings: Record<string, unknown>, intl: IntlShape): SelectProps.Option[] => {
  const options: SelectProps.Option[] = [];
  if (settings.DiscoveryBucket)
    options.push({
      label: intl.formatMessage(messages.bucketDiscovery),
      value: settings.DiscoveryBucket as string,
      description: settings.DiscoveryBucket as string,
    });
  if (settings.TestSetBucket)
    options.push({
      label: intl.formatMessage(messages.bucketTestSet),
      value: settings.TestSetBucket as string,
      description: settings.TestSetBucket as string,
    });
  if (settings.InputBucket)
    options.push({
      label: intl.formatMessage(messages.bucketInput),
      value: settings.InputBucket as string,
      description: settings.InputBucket as string,
    });
  return options;
};

const DEFAULT_PAGE_SIZE = 10;

const MultiDocDiscoveryPanel = () => {
  const navigate = useNavigate();
  // Settings & configuration profiles
  const { settings } = useSettingsContext();
  const { versions, loading: versionsLoading, getVersionOptions, fetchVersions } = useConfigurationVersions();
  const { isAdmin, loading: roleLoading, sessionError, subject } = useUserRole();
  const ownUploadFolder = ownDiscoveryUploadFolder(subject);
  // Who may create a profile: an Admin, or an Author within their scope (#2366).
  const createAbility = useProfileCreateAbility();
  // Nothing is offered or said until the role is known: an Admin whose role has not
  // loaded must neither see a non-Admin's short list nor be told to ask an Admin.
  const roleKnown = !roleLoading && !sessionError;
  const intl = useIntl();
  // Only the profiles this user may save into; the server refuses the others.
  const profileOptions = roleKnown ? writableProfileOptions(getVersionOptions(), versions, isAdmin) : [];
  const noWritableProfile = roleKnown && !versionsLoading && versions.length > 0 && profileOptions.length === 0;
  const { formatDateTime, formatFixed, formatNumber } = useFormatters();
  // The chosen profile's name is kept, not its option: an option's label can be catalog text
  // ("production (Active)"), which must follow a language switch.
  const [selectedVersionName, setSelectedVersionName] = useState<string | null>(null);
  const selectedVersion: SelectProps.Option | null = selectedVersionName
    ? (profileOptions.find((option) => option.value === selectedVersionName) ?? { label: selectedVersionName, value: selectedVersionName })
    : null;
  // Save mode: 'augment' (default) adds to the profile's existing schema;
  // 'replace' clears it first so discovery rebuilds the schema from scratch.
  const [saveMode, setSaveMode] = useState<'augment' | 'replace'>('augment');
  const replaceOnActive = isReplaceOnActive(saveMode, selectedVersion?.value, versions);
  const [showCreateVersionModal, setShowCreateVersionModal] = useState(false);

  // Input mode
  const [inputMode, setInputMode] = useState<string>('s3path');
  // The chosen bucket's value is kept, not its option, whose label is catalog text.
  const [selectedBucketValue, setSelectedBucketValue] = useState<string | null>(null);
  const [s3Prefix, setS3Prefix] = useState('');
  const bucketOptions = getBucketOptions(settings, intl);
  const selectedBucket = bucketOptions.find((option) => option.value === selectedBucketValue) ?? null;
  const [zipFile, setZipFile] = useState<File | null>(null);

  // State
  const [jobs, setJobs] = useState<MultiDocJob[]>([]);
  const [loading, setLoading] = useState(false);
  const [starting, setStarting] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<Said | string | null>(null);
  const [selectedJobs, setSelectedJobs] = useState<MultiDocJob[]>([]);
  const [isDeleting, setIsDeleting] = useState(false);

  // Table controls: search, time range, pagination, preferences, sorting
  const [filterText, setFilterText] = useState('');
  const [currentPage, setCurrentPage] = useState(1);
  const TIME_RANGE_OPTIONS = timeRangeOptions(intl);
  // The value is kept, not the option, so the label follows the UI's language.
  const [selectedTimeRangeValue, setSelectedTimeRangeValue] = useState<string>(DEFAULT_TIME_RANGE);
  const selectedTimeRange =
    TIME_RANGE_OPTIONS.find((option) => option.value === selectedTimeRangeValue) ??
    TIME_RANGE_OPTIONS.find((option) => option.value === DEFAULT_TIME_RANGE)!;
  const [sortingColumn, setSortingColumn] = useState<{ sortingField: string }>({ sortingField: 'createdAt' });
  const [sortingDescending, setSortingDescending] = useState(true);
  const [tablePreferences, setTablePreferences] = useState({
    pageSize: DEFAULT_PAGE_SIZE,
    visibleContent: ['source', 'status', 'currentStep', 'totalDocuments', 'clustersFound', 'version', 'createdAt', 'duration', 'result'],
  });

  // Timer for elapsed time
  const [, setTick] = useState(0);

  // `silent` skips the loading spinner so the status poll doesn't flicker the
  // table on every tick.
  const loadJobs = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    try {
      const response = await client.graphql({ query: listDiscoveryJobs });
      const allJobs = (response as any)?.data?.listDiscoveryJobs?.DiscoveryJobs || [];
      // Filter to multi-document jobs only
      const multiDocJobs = allJobs.filter((j: any) => j.jobType === 'multi-document');
      setJobs(multiDocJobs);
    } catch (err: any) {
      console.error('Failed to load jobs:', err);
      if (!silent) setError(say(messages.loadJobsFailed));
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  // Load jobs on mount
  useEffect(() => {
    loadJobs();
  }, [loadJobs]);

  // Poll for status updates + refresh the elapsed-time display while any job is
  // active. Real-time GraphQL subscriptions were removed with AppSync (the REST
  // transport has no push channel), so polling is the only way active jobs
  // advance past PENDING here.
  useEffect(() => {
    const hasActiveJobs = jobs.some((j) => !['COMPLETED', 'FAILED'].includes(j.status));
    if (!hasActiveJobs) return;
    const timer = setInterval(() => {
      setTick((t) => t + 1);
      loadJobs(true);
    }, 5000);
    return () => clearInterval(timer);
  }, [jobs, loadJobs]);

  const handleStartDiscovery = async () => {
    if (!selectedVersion) {
      setError(say(messages.selectProfile));
      return;
    }
    if (selectedVersion.value === 'default') {
      setError(say(messages.defaultReadOnly));
      return;
    }
    // Before the zip is uploaded: the server would refuse the start call, leaving the
    // uploaded zip behind.
    if (replaceOnActive) {
      setError(say(replaceGuardMessages.replaceOnActive));
      return;
    }

    setStarting(true);
    setError(null);

    try {
      if (inputMode === 'zip' && zipFile) {
        setUploading(true);
        // The upload's key is new for every upload; the start names it, and the
        // server refuses a zip start that does not.
        const objectKey = await uploadDiscoveryZip(zipFile, selectedVersion.value!);
        setUploading(false);

        const startResponse = await client.graphql({
          query: startMultiDocDiscovery,
          variables: {
            configVersion: selectedVersion.value!,
            zipFileName: zipFile.name,
            zipFileSize: zipFile.size,
            s3Prefix: objectKey,
            saveMode,
          },
        });

        const job = (startResponse as any)?.data?.startMultiDocDiscovery;
        if (job) {
          setJobs((prev) => [job, ...prev]);
        }
      } else {
        // S3 path mode
        if (!selectedBucket && !s3Prefix) {
          setError(say(messages.selectBucketAndPrefix));
          setStarting(false);
          return;
        }

        const startResponse = await client.graphql({
          query: startMultiDocDiscovery,
          variables: {
            s3Bucket: selectedBucket?.value || undefined,
            s3Prefix: s3Prefix || undefined,
            configVersion: selectedVersion.value!,
            saveMode,
          },
        });

        const job = (startResponse as any)?.data?.startMultiDocDiscovery;
        if (job) {
          setJobs((prev) => [job, ...prev]);
        }
      }

      // Reset form
      setZipFile(null);
      setSelectedBucketValue(null);
      setS3Prefix('');
    } catch (err: any) {
      console.error('Failed to start discovery:', err);
      setError(err instanceof UiError ? saidOfError(err) : err?.errors?.[0]?.message || err?.message || say(messages.startFailed));
    } finally {
      setStarting(false);
      setUploading(false);
    }
  };

  const handleDeleteJobs = async () => {
    if (selectedJobs.length === 0) return;
    setIsDeleting(true);
    setError(null);
    try {
      // Settled one by one: a job that is still running is refused, and the others
      // in the selection are deleted regardless.
      const outcomes = await Promise.allSettled(
        selectedJobs.map((job) => client.graphql({ query: deleteDiscoveryJob, variables: { jobId: job.jobId } })),
      );
      const deleted = selectedJobs.filter((_, i) => outcomes[i].status === 'fulfilled').map((job) => job.jobId);
      setJobs((prev) => prev.filter((j) => !deleted.includes(j.jobId)));
      setSelectedJobs(selectedJobs.filter((job) => !deleted.includes(job.jobId)));
      const refused = outcomes.find((outcome): outcome is PromiseRejectedResult => outcome.status === 'rejected');
      if (refused) {
        console.error('Failed to delete jobs:', refused.reason);
        setError(say(messages.deleteFailed, { message: saidOfError(refused.reason) }));
      }
    } finally {
      setIsDeleting(false);
    }
  };

  /** The status as the table shows it: its label in the UI's language, or the stored value when the page has none. */
  const statusLabel = (status: string): string =>
    Object.hasOwn(STATUS_MESSAGE_KEYS, status)
      ? intl.formatMessage(messages[STATUS_MESSAGE_KEYS[status as keyof typeof STATUS_MESSAGE_KEYS]])
      : status;

  const renderStatus = (status: string) => {
    switch (status) {
      case 'COMPLETED':
        return <StatusIndicator type="success">{statusLabel(status)}</StatusIndicator>;
      case 'FAILED':
        return <StatusIndicator type="error">{statusLabel(status)}</StatusIndicator>;
      case 'QUEUED':
        return <StatusIndicator type="pending">{statusLabel(status)}</StatusIndicator>;
      default:
        return <StatusIndicator type="in-progress">{statusLabel(status)}</StatusIndicator>;
    }
  };

  /** Derive a human-readable source description for the job. */
  const getJobSource = (item: MultiDocJob): string => {
    // If documentKey is populated (e.g., S3 prefix path), show it
    if (item.documentKey) {
      return item.documentKey;
    }
    // Fallback: show doc count if available
    if (item.totalDocuments) {
      return intl.formatMessage(messages.sourceDocuments, { count: item.totalDocuments });
    }
    return intl.formatMessage(messages.sourceFallback);
  };

  /** Render the Result column — show discovered class names as badges, errors, or progress. */
  const renderResultCell = (item: MultiDocJob): React.JSX.Element => {
    // SUCCESS: show discovered class names
    if (item.status === 'COMPLETED') {
      const classes = parseDiscoveredClasses(item.discoveredClasses);
      if (classes.length > 0) {
        const classNames = classes.filter((c) => !c.error).map((c) => c.classification);
        const errorCount = classes.filter((c) => c.error).length;
        return (
          <Box>
            <SpaceBetween size="xxs" direction="horizontal">
              {classNames.slice(0, 5).map((name, idx) => (
                <Badge key={idx} color="green">
                  {name}
                </Badge>
              ))}
              {classNames.length > 5 && (
                <Badge color="grey">{intl.formatMessage(messages.moreClasses, { count: classNames.length - 5 })}</Badge>
              )}
            </SpaceBetween>
            {errorCount > 0 && (
              <Box fontSize="body-s" color="text-status-error" margin={{ top: 'xxs' }}>
                {intl.formatMessage(messages.clustersFailed, { count: errorCount })}
              </Box>
            )}
          </Box>
        );
      }
      return (
        <Box fontSize="body-s" color="text-body-secondary">
          <FormattedMessage {...messages.discoveryCompleted} />
        </Box>
      );
    }

    // FAILED: show error
    if (item.status === 'FAILED') {
      const errorMsg = item.errorMessage ? describeServerText(item.errorMessage, intl) : intl.formatMessage(messages.unknownError);
      return (
        <ExpandableSection variant="footer" headerText={intl.formatMessage(messages.showErrorDetails)} defaultExpanded={false}>
          <Box fontSize="body-s" color="text-status-error">
            {errorMsg}
          </Box>
        </ExpandableSection>
      );
    }

    // IN-PROGRESS: show current step
    if (item.currentStep) {
      return (
        <Box fontSize="body-s" color="text-body-secondary">
          <StatusIndicator type="in-progress">{pipelineStepLabel(intl, item.currentStep) || item.currentStep}</StatusIndicator>
        </Box>
      );
    }

    // QUEUED
    if (item.status === 'QUEUED') {
      return (
        <Box fontSize="body-s" color="text-body-secondary">
          <FormattedMessage {...messages.waitingInQueue} />
        </Box>
      );
    }

    return <span>—</span>;
  };

  /** Get the current step label for display. */
  const getCurrentStepLabel = (item: MultiDocJob): string => {
    if (item.status === 'COMPLETED') return pipelineStepLabel(intl, 'COMPLETED') as string;
    if (item.status === 'FAILED') return intl.formatMessage(messages.statusFailed);
    if (item.currentStep) {
      return pipelineStepLabel(intl, item.currentStep) || item.currentStep;
    }
    return '—';
  };

  // Sort jobs by the selected column, text in the UI's language
  const sortedJobs = sortJobs(jobs, sortingColumn.sortingField, sortingDescending, intl.locale, ['totalDocuments', 'clustersFound'], {
    status: (job) => statusLabel(job.status),
  });

  // Compute time range cutoff
  const timeRangeCutoff = selectedTimeRange.value === 'all' ? 0 : Date.now() - Number(selectedTimeRange.value) * 60 * 60 * 1000;

  // Filter by time range and search text
  const filteredJobs = sortedJobs.filter((job) => {
    // Time range filter
    if (timeRangeCutoff > 0 && job.createdAt) {
      const jobTime = parseUtcTimestamp(job.createdAt)?.getTime();
      if (jobTime && jobTime < timeRangeCutoff) return false;
    }
    // Text filter
    if (filterText) {
      const search = filterText.toLowerCase();
      const classes = parseDiscoveredClasses(job.discoveredClasses);
      const classNames = classes
        .map((c) => c.classification)
        .join(' ')
        .toLowerCase();
      const matchesText =
        (job.jobId || '').toLowerCase().includes(search) ||
        (job.version || '').toLowerCase().includes(search) ||
        (job.status || '').toLowerCase().includes(search) ||
        statusLabel(job.status || '')
          .toLowerCase()
          .includes(search) ||
        (job.currentStep || '').toLowerCase().includes(search) ||
        getCurrentStepLabel(job).toLowerCase().includes(search) ||
        (job.errorMessage || '').toLowerCase().includes(search) ||
        describeServerText(job.errorMessage || '', intl)
          .toLowerCase()
          .includes(search) ||
        (job.documentKey || '').toLowerCase().includes(search) ||
        classNames.includes(search);
      if (!matchesText) return false;
    }
    return true;
  });

  // Paginate
  const pageSize = tablePreferences.pageSize || DEFAULT_PAGE_SIZE;
  const totalPages = Math.max(1, Math.ceil(filteredJobs.length / pageSize));
  const paginatedJobs = filteredJobs.slice((currentPage - 1) * pageSize, currentPage * pageSize);

  const columnDefinitions = [
    {
      id: 'source',
      header: intl.formatMessage(messages.columnSource),
      cell: (item: MultiDocJob) => {
        const source = getJobSource(item);
        return <Link onFollow={() => navigate(`${DISCOVERY_JOB_PATH}/${item.jobId}`)}>{source}</Link>;
      },
      sortingField: 'documentKey',
    },
    {
      id: 'status',
      header: intl.formatMessage(messages.columnStatus),
      cell: (item: MultiDocJob) => renderStatus(item.status),
      sortingField: 'status',
      // The widths of Status, Current Step, Duration and Result fit their widest fr-CA cell,
      // measured in the browser at the default font, with the 40 px a cell keeps for its padding:
      // the status « REGROUPEMENT » with its icon is 131 px (130 cut it, and « En file d’attente »,
      // « PLONGEMENT », « PRÉPARATION »), the step « Regroupement des documents » 201 px (170 cut it),
      // the duration « 159 min 59 s » about 83 px (90 cut « 9 min 59 s »), and the same step with its
      // icon in Result 223 px (250 cut it). Each width is that plus 40, plus a few to spare.
      width: 177,
    },
    {
      id: 'currentStep',
      header: intl.formatMessage(messages.columnCurrentStep),
      cell: (item: MultiDocJob) => getCurrentStepLabel(item),
      width: 247,
    },
    {
      id: 'totalDocuments',
      header: intl.formatMessage(messages.columnDocuments),
      cell: (item: MultiDocJob) => (item.totalDocuments != null ? formatNumber(item.totalDocuments) : '—'),
      // These three widths fit their fr-CA headers, measured in the browser at the default font: a
      // header cell keeps 40 px for its padding and sort icon. « Documents » is 80 px (100 cut it to
      // « Docu… », as it did the English), « Groupes » 58 px (90 cut it to « Grou… ») and
      // « Profil de configuration » 157 px (140 cut it to « Profil de con… »); each width is the
      // text plus 40, plus a few to spare.
      width: 125,
    },
    {
      id: 'clustersFound',
      header: intl.formatMessage(messages.columnClusters),
      cell: (item: MultiDocJob) => (item.clustersFound != null ? formatNumber(item.clustersFound) : '—'),
      width: 105,
    },
    {
      id: 'version',
      header: intl.formatMessage(messages.columnConfigProfile),
      cell: (item: MultiDocJob) => formatConfigVersionLink(item.version, versions as unknown as ConfigVersion[]),
      width: 205,
    },
    {
      id: 'createdAt',
      header: intl.formatMessage(messages.columnCreated),
      cell: (item: MultiDocJob) => {
        const d = parseUtcTimestamp(item.createdAt);
        if (!d) return '—';
        return formatDateTime(d, {
          month: 'short',
          day: 'numeric',
          hour: '2-digit',
          minute: '2-digit',
        });
      },
      sortingField: 'createdAt',
      width: 150,
    },
    {
      id: 'duration',
      header: intl.formatMessage(messages.columnDuration),
      cell: (item: MultiDocJob) =>
        formatElapsed(intl, item.createdAt, ['COMPLETED', 'FAILED'].includes(item.status) ? item.updatedAt : undefined),
      width: 125,
    },
    {
      id: 'result',
      header: intl.formatMessage(messages.columnResult),
      cell: (item: MultiDocJob) => renderResultCell(item),
      minWidth: 268,
    },
    {
      id: 'jobId',
      header: intl.formatMessage(messages.columnJobId),
      cell: (item: MultiDocJob) => (
        <Box fontSize="body-s" color="text-body-secondary">
          {item.jobId.substring(0, 12)}...
        </Box>
      ),
      // 195 rather than 140: the fr-CA header « Identifiant du travail » is 146 px wide at the
      // default font and a header cell keeps 40 px for its padding, so 140 cut it (measured in
      // the browser with the column shown). 146 + 40 = 186, plus a few to spare.
      width: 195,
    },
  ];

  return (
    <SpaceBetween size="l">
      {error && (
        <Alert type="error" dismissible onDismiss={() => setError(null)}>
          {formatSaid(intl, error)}
        </Alert>
      )}

      <Alert type="warning" header={intl.formatMessage(messages.importantNoticeHeader)}>
        <FormattedMessage {...messages.importantNotice} />
      </Alert>

      <TextContent>
        <p>
          <FormattedMessage {...messages.intro} values={{ strong: bold }} />
        </p>
      </TextContent>

      {/* Start New Discovery */}
      <Container
        header={
          <Header variant="h2" description={intl.formatMessage(messages.startDescription)}>
            <FormattedMessage {...messages.startHeader} />
          </Header>
        }
      >
        <SpaceBetween size="m">
          {/* Config Profile */}
          <FormField
            label={intl.formatMessage(messages.profileLabel)}
            description={
              isAdmin ? intl.formatMessage(messages.profileDescriptionAdmin) : intl.formatMessage(writableProfileMessages.pickerDescription)
            }
          >
            <SpaceBetween size="xs" direction="horizontal" alignItems="end">
              <Select
                selectedOption={selectedVersion}
                onChange={({ detail }) => setSelectedVersionName(detail.selectedOption.value ?? null)}
                options={profileOptions}
                placeholder={
                  noWritableProfile
                    ? intl.formatMessage(writableProfileMessages.noneWritablePlaceholder)
                    : intl.formatMessage(messages.profilePlaceholder)
                }
                disabled={noWritableProfile}
                loadingText={intl.formatMessage(messages.profilesLoading)}
                statusType={versionsLoading || !roleKnown ? 'loading' : 'finished'}
              />
              {createAbility.offered && (
                <Button
                  iconName="add-plus"
                  onClick={() => setShowCreateVersionModal(true)}
                  disabled={starting || !createAbility.enabled}
                  disabledReason={createAbility.disabledReason}
                >
                  <FormattedMessage {...messages.createProfile} />
                </Button>
              )}
            </SpaceBetween>
          </FormField>

          {noWritableProfile && (
            <Alert type="info" header={intl.formatMessage(writableProfileMessages.noneWritableHeader)}>
              {intl.formatMessage(writableProfileMessages.noneWritable)}
            </Alert>
          )}

          {selectedVersion?.value === 'default' && (
            <Alert type="warning">
              <FormattedMessage {...messages.defaultProfileReadOnly} values={{ strong: bold }} />
            </Alert>
          )}

          {/* Save Mode */}
          <FormField label={intl.formatMessage(messages.saveModeLabel)} description={intl.formatMessage(messages.saveModeDescription)}>
            <RadioGroup
              value={saveMode}
              onChange={({ detail }) => setSaveMode(detail.value as 'augment' | 'replace')}
              items={[
                {
                  value: 'augment',
                  label: intl.formatMessage(messages.saveModeAdd),
                  description: intl.formatMessage(messages.saveModeAddDescription),
                },
                {
                  value: 'replace',
                  label: intl.formatMessage(messages.saveModeReplace),
                  description: intl.formatMessage(messages.saveModeReplaceDescription),
                },
              ]}
            />
          </FormField>

          {replaceOnActive && <Alert type="error">{intl.formatMessage(replaceGuardMessages.replaceOnActive)}</Alert>}
          {saveMode === 'replace' && selectedVersion && !replaceOnActive && (
            <Alert type="warning">
              <FormattedMessage {...messages.replaceWarning} values={{ profile: selectedVersion.value ?? '', strong: bold }} />
            </Alert>
          )}

          {/* Input Mode */}
          <FormField label={intl.formatMessage(messages.documentSourceLabel)}>
            <Tiles
              value={inputMode}
              onChange={({ detail }) => setInputMode(detail.value)}
              items={[
                {
                  value: 's3path',
                  label: intl.formatMessage(messages.sourceS3Path),
                  description: intl.formatMessage(messages.sourceS3PathDescription),
                },
                {
                  value: 'zip',
                  label: intl.formatMessage(messages.sourceZip),
                  description: intl.formatMessage(messages.sourceZipDescription),
                },
              ]}
            />
          </FormField>

          {/* S3 Path inputs */}
          {inputMode === 's3path' && (
            <ColumnLayout columns={2}>
              <FormField label={intl.formatMessage(messages.bucketLabel)} description={intl.formatMessage(messages.bucketDescription)}>
                <Select
                  selectedOption={selectedBucket}
                  onChange={({ detail }) => {
                    setSelectedBucketValue(detail.selectedOption.value ?? null);
                    setS3Prefix((current) =>
                      prefixForBucket(
                        detail.selectedOption.value,
                        settings.DiscoveryBucket as string | undefined,
                        current,
                        ownUploadFolder,
                      ),
                    );
                  }}
                  options={bucketOptions}
                  placeholder={intl.formatMessage(messages.bucketPlaceholder)}
                />
              </FormField>
              <FormField
                label={intl.formatMessage(messages.prefixLabel)}
                description={intl.formatMessage(messages.prefixDescription)}
                constraintText={
                  ownUploadFolder && selectedBucket?.value && selectedBucket.value === settings.DiscoveryBucket
                    ? intl.formatMessage(ownUploadFolderMessages.discoveryBucketHint, { folder: ownUploadFolder })
                    : undefined
                }
              >
                <Input value={s3Prefix} onChange={({ detail }) => setS3Prefix(detail.value)} placeholder="documents/my-collection/" />
              </FormField>
            </ColumnLayout>
          )}

          {/* Zip Upload */}
          {inputMode === 'zip' && (
            <FormField label={intl.formatMessage(messages.zipLabel)} description={intl.formatMessage(messages.zipDescription)}>
              <SpaceBetween size="xs" direction="horizontal">
                <input type="file" accept=".zip" onChange={(e) => setZipFile(e.target.files?.[0] || null)} style={{ fontSize: '14px' }} />
                {zipFile && (
                  <Badge color="green">
                    {intl.formatMessage(messages.zipBadge, { name: zipFile.name, size: formatFixed(zipFile.size / 1024 / 1024, 1) })}
                  </Badge>
                )}
              </SpaceBetween>
            </FormField>
          )}

          {/* Start Button */}
          <Box float="right">
            <Button
              variant="primary"
              onClick={handleStartDiscovery}
              loading={starting || uploading}
              disabled={
                !selectedVersion ||
                selectedVersion.value === 'default' ||
                replaceOnActive ||
                (inputMode === 'zip' && !zipFile) ||
                (inputMode === 's3path' && !s3Prefix)
              }
            >
              {uploading
                ? intl.formatMessage(messages.uploading)
                : starting
                  ? intl.formatMessage(messages.starting)
                  : intl.formatMessage(messages.startDiscovery)}
            </Button>
          </Box>
        </SpaceBetween>
      </Container>

      {/* Jobs Table */}
      <Table
        columnDefinitions={columnDefinitions}
        items={paginatedJobs}
        loading={loading}
        loadingText={intl.formatMessage(messages.loadingJobs)}
        resizableColumns
        sortingColumn={sortingColumn}
        sortingDescending={sortingDescending}
        onSortingChange={({ detail }) => {
          setSortingColumn(detail.sortingColumn as { sortingField: string });
          setSortingDescending(detail.isDescending ?? false);
          setCurrentPage(1);
        }}
        selectionType="multi"
        selectedItems={selectedJobs}
        onSelectionChange={({ detail }) => setSelectedJobs(detail.selectedItems as MultiDocJob[])}
        trackBy="jobId"
        visibleColumns={tablePreferences.visibleContent}
        variant="container"
        filter={
          <TextFilter
            filteringPlaceholder={intl.formatMessage(messages.filterPlaceholder)}
            filteringText={filterText}
            onChange={({ detail }) => {
              setFilterText(detail.filteringText);
              setCurrentPage(1);
            }}
          />
        }
        pagination={
          <Pagination
            currentPageIndex={currentPage}
            pagesCount={totalPages}
            onChange={({ detail }) => setCurrentPage(detail.currentPageIndex)}
          />
        }
        empty={
          <Box textAlign="center" color="inherit">
            <b>
              <FormattedMessage {...messages.emptyTitle} />
            </b>
            <Box padding={{ bottom: 's' }} variant="p" color="inherit">
              {filterText ? intl.formatMessage(messages.emptyFiltered) : intl.formatMessage(messages.emptyNoJobs)}
            </Box>
          </Box>
        }
        header={
          <Header
            counter={`(${formatNumber(filteredJobs.length)})`}
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <Select
                  selectedOption={selectedTimeRange}
                  onChange={({ detail }) => {
                    setSelectedTimeRangeValue(detail.selectedOption.value ?? DEFAULT_TIME_RANGE);
                    setCurrentPage(1);
                  }}
                  options={TIME_RANGE_OPTIONS}
                  triggerVariant="option"
                />
                <Button
                  iconName="refresh"
                  variant="icon"
                  onClick={() => loadJobs()}
                  loading={loading}
                  ariaLabel={intl.formatMessage(messages.refreshJobs)}
                />
                <Button
                  iconName="remove"
                  variant="icon"
                  onClick={handleDeleteJobs}
                  loading={isDeleting}
                  disabled={selectedJobs.length === 0}
                  ariaLabel={intl.formatMessage(messages.deleteJobs)}
                />
              </SpaceBetween>
            }
          >
            <FormattedMessage {...messages.jobsHeader} />
          </Header>
        }
        preferences={
          <CollectionPreferences
            title={intl.formatMessage(messages.preferencesTitle)}
            confirmLabel={intl.formatMessage(messages.confirm)}
            cancelLabel={intl.formatMessage(messages.cancel)}
            preferences={tablePreferences}
            onConfirm={({ detail }) => setTablePreferences(detail as typeof tablePreferences)}
            pageSizePreference={{
              title: intl.formatMessage(messages.pageSizeTitle),
              options: [10, 25, 50].map((count) => ({ value: count, label: intl.formatMessage(messages.pageSizeOption, { count }) })),
            }}
            visibleContentPreference={{
              title: intl.formatMessage(messages.visibleColumnsTitle),
              options: [
                {
                  label: intl.formatMessage(messages.jobProperties),
                  options: [
                    { id: 'source', label: intl.formatMessage(messages.columnSource) },
                    { id: 'status', label: intl.formatMessage(messages.columnStatus) },
                    { id: 'currentStep', label: intl.formatMessage(messages.columnCurrentStep) },
                    { id: 'totalDocuments', label: intl.formatMessage(messages.columnDocuments) },
                    { id: 'clustersFound', label: intl.formatMessage(messages.columnClusters) },
                    { id: 'version', label: intl.formatMessage(messages.columnConfigProfile) },
                    { id: 'createdAt', label: intl.formatMessage(messages.columnCreated) },
                    { id: 'duration', label: intl.formatMessage(messages.columnDuration) },
                    { id: 'result', label: intl.formatMessage(messages.columnResult) },
                    { id: 'jobId', label: intl.formatMessage(messages.columnJobId) },
                  ],
                },
              ],
            }}
          />
        }
      />

      <CreateConfigProfileModal
        visible={showCreateVersionModal}
        onDismiss={() => setShowCreateVersionModal(false)}
        defaultSourceVersion={selectedVersion?.value ?? null}
        infoText={intl.formatMessage(messages.createProfileInfo)}
        onCreated={async (versionName) => {
          setShowCreateVersionModal(false);
          await fetchVersions();
          setSelectedVersionName(versionName);
        }}
      />
    </SpaceBetween>
  );
};

export default MultiDocDiscoveryPanel;
