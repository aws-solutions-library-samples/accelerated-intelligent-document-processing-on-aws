// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Badge,
  Box,
  Button,
  Checkbox,
  ColumnLayout,
  Container,
  ExpandableSection,
  Header,
  KeyValuePairs,
  Link,
  Modal,
  ProgressBar,
  SpaceBetween,
  Spinner,
  StatusIndicator,
  Table,
  Tiles,
} from '@cloudscape-design/components';

import {
  deleteDataset,
  estimateMonthlyStorageUsd,
  formatBytes,
  formatUsd,
  getCatalog,
  listJobs,
  startIngest,
  type IngestJob,
  type VariantCatalog,
} from './api';
import {
  createText,
  defineMessages,
  errorText,
  WordedError,
  type MessageDescriptor,
  type NoMessageValues,
  type TagFunction,
  type Text,
} from './i18n.generated';
import type { FeatureContext } from './types';

const messages = defineMessages<{
  loading: NoMessageValues;
  errorHeader: NoMessageValues;
  noEndpoint: NoMessageValues;
  noticeStarted: { readonly count: number; readonly testSetId: string };
  noticeDeleted: { readonly count: number; readonly testSetId: string };
  description: { readonly link: TagFunction; readonly count: number; readonly size: string };
  chooseSize: NoMessageValues;
  tileLabel: { readonly label: string; readonly size: string };
  tileDescription: { readonly files: number; readonly variants: number; readonly summary: string };
  tierCleanLabel: NoMessageValues;
  tierCleanSummary: NoMessageValues;
  tierLightLabel: NoMessageValues;
  tierLightSummary: NoMessageValues;
  tierRepresentativeLabel: NoMessageValues;
  tierRepresentativeSummary: NoMessageValues;
  tierFullLabel: NoMessageValues;
  tierFullSummary: NoMessageValues;
  customLabel: NoMessageValues;
  customDescription: NoMessageValues;
  variantsHeader: { readonly selected: number; readonly total: number };
  variantsHeaderDescription: NoMessageValues;
  selectAll: NoMessageValues;
  clear: NoMessageValues;
  variantRow: { readonly b: TagFunction; readonly hint: TagFunction; readonly name: string; readonly size: string; readonly files: number; readonly note: string };
  noteOriginal: NoMessageValues;
  noteDefault: NoMessageValues;
  noteArchetype2: NoMessageValues;
  noteArchetype9: NoMessageValues;
  noteCustom22: NoMessageValues;
  noteCustom23: NoMessageValues;
  noteCustom15: NoMessageValues;
  noteArchetype: NoMessageValues;
  noteCustom: NoMessageValues;
  noteOther: NoMessageValues;
  documents: NoMessageValues;
  downloadSize: NoMessageValues;
  estStorage: NoMessageValues;
  perMonth: { readonly amount: string };
  testSet: NoMessageValues;
  storageEstimate: { readonly price: string };
  alreadyHeader: { readonly testSetId: string };
  alreadyBody: { readonly count: number };
  deploy: NoMessageValues;
  refresh: NoMessageValues;
  jobsHeader: NoMessageValues;
  jobsDescription: NoMessageValues;
  jobsEmpty: { readonly b: TagFunction };
  jobCustomVariants: { readonly count: number };
  colStatus: NoMessageValues;
  colProgress: NoMessageValues;
  colIssues: NoMessageValues;
  colStarted: NoMessageValues;
  colActions: NoMessageValues;
  statusStarting: NoMessageValues;
  statusRunning: NoMessageValues;
  statusCompleted: NoMessageValues;
  statusFailed: NoMessageValues;
  jobDocsInBucket: { readonly count: number };
  jobProgressInfo: { readonly done: number; readonly planned: number };
  jobSkipped: { readonly count: number };
  jobFailed: { readonly count: number };
  deleteTestSet: NoMessageValues;
  runningHeader: NoMessageValues;
  runningDescription: NoMessageValues;
  runningBody: { readonly b: TagFunction; readonly code: TagFunction; readonly example: string; readonly profile: string };
  runningNote: { readonly code: TagFunction };
  modalDeployHeader: NoMessageValues;
  cancel: NoMessageValues;
  startIngest: NoMessageValues;
  noiseVariants: NoMessageValues;
  deployWarning: { readonly size: string; readonly fullSize: string };
  delete: NoMessageValues;
  deleteBody: { readonly code: TagFunction; readonly testSetId: string };
  deleteWarning: NoMessageValues;
}>({
  loading: {
    id: 'extensions.confbenchTestset.page.loading',
    defaultMessage: 'Loading the ConfBench variant catalog…',
    description: "Text under the spinner while the Test Set - ConfBench extension's page loads its catalog of noise variants. A variant is one version of the benchmark documents with one kind of degradation (noise) applied. ConfBench is a product name.",
  },
  errorHeader: {
    id: 'extensions.confbenchTestset.page.errorHeader',
    defaultMessage: 'Something went wrong',
    description: "Header of the red error alert at the top of the Test Set - ConfBench extension's page. The error text under it comes from the server or from another message.",
  },
  noEndpoint: {
    id: 'extensions.confbenchTestset.page.noEndpoint',
    defaultMessage: 'No feature API endpoint configured for this extension.',
    description: "Error shown in the red alert on the Test Set - ConfBench extension's page when the extension has no web address for its own API. A feature API is the extension's own API.",
  },
  noticeStarted: {
    id: 'extensions.confbenchTestset.page.noticeStarted',
    defaultMessage: 'Started ingest of {count, plural, one {# documents} other {# documents}} into test set "{testSetId}". This runs in the background — you can leave this page.',
    description: "Green confirmation shown on the Test Set - ConfBench extension's page after the user starts an ingest (a job that copies benchmark documents into a Test Studio test set). {count} is the number of documents planned, such as 525. {testSetId} is the id of the test set, such as confbench-light; keep it as written, with the quotation marks around it. The English uses the same word for one and many.",
  },
  noticeDeleted: {
    id: 'extensions.confbenchTestset.page.noticeDeleted',
    defaultMessage: 'Deleted test set "{testSetId}" ({count, plural, one {# objects} other {# objects}} removed).',
    description: "Green confirmation shown on the Test Set - ConfBench extension's page after the user deletes a test set. {testSetId} is the id of the test set, such as confbench-light; keep it as written. {count} is the number of stored files (objects) removed, such as 75. The English uses the same word for one and many.",
  },
  description: {
    id: 'extensions.confbenchTestset.page.description',
    defaultMessage: 'Deploy the <link>amazon/ConfBench</link> benchmark into Test Studio. 75 verified FCC invoices, each degraded by up to 21 Augraphy noise pipelines — {count, plural, one {# documents} other {# documents}}, {size} in total. Choose how much to ingest; nothing is downloaded until you start a job.',
    description: "Line under the heading of the first box on the Test Set - ConfBench extension's page. <link>...</link> is a link to the dataset on HuggingFace: keep amazon/ConfBench as written inside it. Test Studio is the name of a web UI screen: use the name the web UI's navigation shows for Test Studio. FCC and Augraphy are names; keep them. {count} is the number of documents in the whole dataset, such as 1346. {size} is the size of the whole dataset with its unit, such as 32.71 GB. The English uses the same word for one and many.",
  },
  chooseSize: {
    id: 'extensions.confbenchTestset.page.chooseSize',
    defaultMessage: 'Choose a dataset size',
    description: "Heading of the first box on the Test Set - ConfBench extension's page, above the choice of how much of the dataset to deploy.",
  },
  tileLabel: {
    id: 'extensions.confbenchTestset.tiers.tileLabel',
    defaultMessage: '{label} — {size}',
    description: "Title of one size choice (a tile) on the Test Set - ConfBench extension's page. {label} is the name of the size choice, such as Light noise. {size} is the download size with its unit, such as 1.2 GB.",
  },
  tileDescription: {
    id: 'extensions.confbenchTestset.tiers.tileDescription',
    defaultMessage: '{files, plural, one {# documents} other {# documents}} ({variants, plural, one {# variant} other {# variants}}). {summary}',
    description: "Text under the title of one size choice (a tile) on the Test Set - ConfBench extension's page. {files} is the number of documents, such as 525. {variants} is the number of noise variants (versions of the documents with one kind of degradation), such as 4. {summary} is a sentence about the size choice and follows the full stop. The English uses the same word for one and many.",
  },
  tierCleanLabel: {
    id: 'extensions.confbenchTestset.tiers.cleanLabel',
    defaultMessage: 'Clean baseline',
    description: "Name of the size choice (tile) with id 'clean' on the Test Set - ConfBench extension's page, shown before the size. Same text as the backend's label for this choice (feature-api/variants.py, TIERS['clean'], line 170).",
  },
  tierCleanSummary: {
    id: 'extensions.confbenchTestset.tiers.cleanSummary',
    defaultMessage: 'The 75 source invoices with no degradation. Equivalent to RealKIE-FCC-Verified; useful as the control arm.',
    description: "Sentence under the size choice with id 'clean' on the Test Set - ConfBench extension's page. Same text as the backend's summary for this choice (feature-api/variants.py, TIERS['clean'], line 171). RealKIE-FCC-Verified is the name of a dataset; keep it as written.",
  },
  tierLightLabel: {
    id: 'extensions.confbenchTestset.tiers.lightLabel',
    defaultMessage: 'Light noise',
    description: "Name of the size choice (tile) with id 'light' on the Test Set - ConfBench extension's page, shown before the size. Same text as the backend's label for this choice (feature-api/variants.py, TIERS['light'], line 177).",
  },
  tierLightSummary: {
    id: 'extensions.confbenchTestset.tiers.lightSummary',
    defaultMessage: 'Clean plus the three lightest degradation pipelines. Enough to see whether noise moves your numbers at all.',
    description: "Sentence under the size choice with id 'light' on the Test Set - ConfBench extension's page. Same text as the backend's summary for this choice (feature-api/variants.py, TIERS['light'], line 178). RealKIE-FCC-Verified is the name of a dataset; keep it as written.",
  },
  tierRepresentativeLabel: {
    id: 'extensions.confbenchTestset.tiers.representativeLabel',
    defaultMessage: 'Representative spread',
    description: "Name of the size choice (tile) with id 'representative' on the Test Set - ConfBench extension's page, shown before the size. Same text as the backend's label for this choice (feature-api/variants.py, TIERS['representative'], line 184).",
  },
  tierRepresentativeSummary: {
    id: 'extensions.confbenchTestset.tiers.representativeSummary',
    defaultMessage: 'One pipeline sampled from each severity band, clean through heavy. The recommended default for calibration work.',
    description: "Sentence under the size choice with id 'representative' on the Test Set - ConfBench extension's page. Same text as the backend's summary for this choice (feature-api/variants.py, TIERS['representative'], line 185). RealKIE-FCC-Verified is the name of a dataset; keep it as written.",
  },
  tierFullLabel: {
    id: 'extensions.confbenchTestset.tiers.fullLabel',
    defaultMessage: 'Full dataset',
    description: "Name of the size choice (tile) with id 'full' on the Test Set - ConfBench extension's page, shown before the size. Same text as the backend's label for this choice (feature-api/variants.py, TIERS['full'], line 199).",
  },
  tierFullSummary: {
    id: 'extensions.confbenchTestset.tiers.fullSummary',
    defaultMessage: 'All 21 noise variants — the complete published benchmark.',
    description: "Sentence under the size choice with id 'full' on the Test Set - ConfBench extension's page. Same text as the backend's summary for this choice (feature-api/variants.py, TIERS['full'], line 200). RealKIE-FCC-Verified is the name of a dataset; keep it as written.",
  },
  customLabel: {
    id: 'extensions.confbenchTestset.tiers.customLabel',
    defaultMessage: 'Choose variants',
    description: "Title of the last size choice (tile) on the Test Set - ConfBench extension's page, which lets the user pick noise variants one by one.",
  },
  customDescription: {
    id: 'extensions.confbenchTestset.tiers.customDescription',
    defaultMessage: 'Hand-pick individual noise pipelines — useful when targeting one specific degradation type. Sizes per variant are shown below.',
    description: "Text under the title of the last size choice (tile) on the Test Set - ConfBench extension's page.",
  },
  variantsHeader: {
    id: 'extensions.confbenchTestset.variants.header',
    defaultMessage: 'Noise variants ({selected} of {total} selected)',
    description: "Title of the expandable list of noise variants on the Test Set - ConfBench extension's page. {selected} is how many the user ticked, {total} how many exist, such as 21.",
  },
  variantsHeaderDescription: {
    id: 'extensions.confbenchTestset.variants.headerDescription',
    defaultMessage: 'Ordered smallest first. Sizes are exact, measured from the published dataset.',
    description: "Text under the title of the expandable list of noise variants on the Test Set - ConfBench extension's page.",
  },
  selectAll: {
    id: 'extensions.confbenchTestset.variants.selectAll',
    defaultMessage: 'Select all',
    description: "Button above the list of noise variants on the Test Set - ConfBench extension's page that ticks every variant.",
  },
  clear: {
    id: 'extensions.confbenchTestset.variants.clear',
    defaultMessage: 'Clear',
    description: "Button above the list of noise variants on the Test Set - ConfBench extension's page that unticks every variant.",
  },
  variantRow: {
    id: 'extensions.confbenchTestset.variants.row',
    defaultMessage: '<b>{name}</b> — {size}, {files, plural, one {# documents} other {# documents}} <hint>({note})</hint>',
    description: "Label of one tick box in the list of noise variants on the Test Set - ConfBench extension's page. {name} is the variant's code name, such as custom16: keep it as written. {size} is its size with a unit, such as 402.4 MB. {files} is its number of documents, such as 75. {note} is a short description of the variant. The English uses the same word for one and many.",
  },
  noteOriginal: {
    id: 'extensions.confbenchTestset.variants.note.original',
    defaultMessage: 'Clean source document — no augmentation',
    description: "Note in brackets after the noise variant named original in the list of variants on the Test Set - ConfBench extension's page. Same text as the backend's note for this variant (feature-api/variants.py, VARIANT_NOTES['original'], line 136). Augraphy is a product name; keep it as written.",
  },
  noteDefault: {
    id: 'extensions.confbenchTestset.variants.note.default',
    defaultMessage: 'Default Augraphy pipeline (partial: 46 of 75 documents)',
    description: "Note in brackets after the noise variant named default in the list of variants on the Test Set - ConfBench extension's page. Same text as the backend's note for this variant (feature-api/variants.py, VARIANT_NOTES['default'], line 137). Augraphy is a product name; keep it as written.",
  },
  noteArchetype2: {
    id: 'extensions.confbenchTestset.variants.note.archetype2',
    defaultMessage: 'Archetype pipeline (partial: 20 of 75 documents)',
    description: "Note in brackets after the noise variant named archetype2 in the list of variants on the Test Set - ConfBench extension's page. Same text as the backend's note for this variant (feature-api/variants.py, VARIANT_NOTES['archetype2'], line 138). Augraphy is a product name; keep it as written.",
  },
  noteArchetype9: {
    id: 'extensions.confbenchTestset.variants.note.archetype9',
    defaultMessage: 'Archetype pipeline (partial: 28 of 75 documents)',
    description: "Note in brackets after the noise variant named archetype9 in the list of variants on the Test Set - ConfBench extension's page. Same text as the backend's note for this variant (feature-api/variants.py, VARIANT_NOTES['archetype9'], line 139). Augraphy is a product name; keep it as written.",
  },
  noteCustom22: {
    id: 'extensions.confbenchTestset.variants.note.custom22',
    defaultMessage: 'Custom pipeline (partial: 29 of 75 documents)',
    description: "Note in brackets after the noise variant named custom22 in the list of variants on the Test Set - ConfBench extension's page. Same text as the backend's note for this variant (feature-api/variants.py, VARIANT_NOTES['custom22'], line 140). Augraphy is a product name; keep it as written.",
  },
  noteCustom23: {
    id: 'extensions.confbenchTestset.variants.note.custom23',
    defaultMessage: 'Custom pipeline (partial: 24 of 75 documents)',
    description: "Note in brackets after the noise variant named custom23 in the list of variants on the Test Set - ConfBench extension's page. Same text as the backend's note for this variant (feature-api/variants.py, VARIANT_NOTES['custom23'], line 141). Augraphy is a product name; keep it as written.",
  },
  noteCustom15: {
    id: 'extensions.confbenchTestset.variants.note.custom15',
    defaultMessage: 'Custom pipeline (partial: 74 of 75 documents)',
    description: "Note in brackets after the noise variant named custom15 in the list of variants on the Test Set - ConfBench extension's page. Same text as the backend's note for this variant (feature-api/variants.py, VARIANT_NOTES['custom15'], line 142). Augraphy is a product name; keep it as written.",
  },
  noteArchetype: {
    id: 'extensions.confbenchTestset.variants.note.archetypeDefault',
    defaultMessage: 'Named archetype degradation pipeline',
    description: "Note in brackets after a noise variant whose code name starts with archetype and that has no note of its own, in the list of variants on the Test Set - ConfBench extension's page. Same text as the backend's default (feature-api/variants.py, variant_note(), line 151).",
  },
  noteCustom: {
    id: 'extensions.confbenchTestset.variants.note.customDefault',
    defaultMessage: 'Custom noise configuration',
    description: "Note in brackets after a noise variant whose code name starts with custom and that has no note of its own, in the list of variants on the Test Set - ConfBench extension's page. Same text as the backend's default (feature-api/variants.py, variant_note(), line 153).",
  },
  noteOther: {
    id: 'extensions.confbenchTestset.variants.note.otherDefault',
    defaultMessage: 'Noise-augmented variant',
    description: "Note in brackets after any other noise variant that has no note of its own, in the list of variants on the Test Set - ConfBench extension's page. Same text as the backend's default (feature-api/variants.py, variant_note(), line 154).",
  },
  documents: {
    id: 'extensions.confbenchTestset.summary.documents',
    defaultMessage: 'Documents',
    description: "Label of a figure on the Test Set - ConfBench extension's page (the first box and the confirmation dialog): the number of documents the chosen size contains.",
  },
  downloadSize: {
    id: 'extensions.confbenchTestset.summary.downloadSize',
    defaultMessage: 'Download size',
    description: "Label of a figure on the Test Set - ConfBench extension's page (the first box and the confirmation dialog): how many bytes the chosen size downloads, shown with a unit such as 1.2 GB.",
  },
  estStorage: {
    id: 'extensions.confbenchTestset.summary.estStorage',
    defaultMessage: 'Est. S3 storage',
    description: "Label of a figure on the Test Set - ConfBench extension's page (the first box and the confirmation dialog): the estimated monthly cost of keeping the documents in Amazon S3. Est. is short for estimated. S3 is a product name.",
  },
  perMonth: {
    id: 'extensions.confbenchTestset.summary.perMonth',
    defaultMessage: '{amount}/month',
    description: "Value of the estimated storage cost on the Test Set - ConfBench extension's page: {amount} is a price already written, such as $0.02 or <$0.01, followed by a per-month rate.",
  },
  testSet: {
    id: 'extensions.confbenchTestset.summary.testSet',
    defaultMessage: 'Test set',
    description: "Label of a figure and column header on the Test Set - ConfBench extension's page and in its dialogs: the id of a Test Studio test set the documents go into. Use the name the web UI uses for a test set.",
  },
  storageEstimate: {
    id: 'extensions.confbenchTestset.summary.storageEstimate',
    defaultMessage: "Storage estimate uses S3 Standard list price (${price}/GB-month, us-east-1) and excludes request and data-transfer charges. Your actual cost depends on region and on the Test Set bucket's retention policy.",
    description: "Small note under the figures on the Test Set - ConfBench extension's page. {price} is a price per gigabyte per month, such as 0.023, in US dollars. S3 Standard and us-east-1 (an AWS Region) are names; keep them as written. Test Set bucket is the storage that holds the web UI's test sets.",
  },
  alreadyHeader: {
    id: 'extensions.confbenchTestset.summary.alreadyHeader',
    defaultMessage: '"{testSetId}" already has data',
    description: "Header of the blue notice on the Test Set - ConfBench extension's page shown when the chosen test set already holds documents. {testSetId} is the id of the test set, such as confbench-light; keep it as written, with the quotation marks.",
  },
  alreadyBody: {
    id: 'extensions.confbenchTestset.summary.alreadyBody',
    defaultMessage: '{count, plural, one {# objects} other {# objects}} are already in this test set. Running an ingest again re-downloads and overwrites the same documents; delete the test set first if you want a clean slate.',
    description: "Text of the blue notice on the Test Set - ConfBench extension's page shown when the chosen test set already holds documents. {count} is the number of stored files (objects), such as 1346. The English uses the same word for one and many.",
  },
  deploy: {
    id: 'extensions.confbenchTestset.summary.deploy',
    defaultMessage: 'Deploy test set',
    description: "Main button on the Test Set - ConfBench extension's page that opens the confirmation dialog to start copying the chosen documents into a test set. It is also named in the empty-table message, which must use the same words.",
  },
  refresh: {
    id: 'extensions.confbenchTestset.summary.refresh',
    defaultMessage: 'Refresh',
    description: "Button on the Test Set - ConfBench extension's page that loads the catalog and the ingest jobs again.",
  },
  jobsHeader: {
    id: 'extensions.confbenchTestset.jobs.header',
    defaultMessage: 'Ingest jobs',
    description: "Heading of the box that lists ingest jobs on the Test Set - ConfBench extension's page. An ingest job copies benchmark documents into a test set in the background.",
  },
  jobsDescription: {
    id: 'extensions.confbenchTestset.jobs.description',
    defaultMessage: 'Ingest runs in the background. Progress updates every 10 seconds while a job is active.',
    description: "Text under the heading of the list of ingest jobs on the Test Set - ConfBench extension's page.",
  },
  jobsEmpty: {
    id: 'extensions.confbenchTestset.jobs.empty',
    defaultMessage: 'No ingest jobs yet. Choose a size above and select <b>Deploy test set</b>.',
    description: "Text of the empty list of ingest jobs on the Test Set - ConfBench extension's page. <b>...</b> names the button Deploy test set: use the same words as that button.",
  },
  jobCustomVariants: {
    id: 'extensions.confbenchTestset.jobs.customVariants',
    defaultMessage: '{count, plural, one {# variants} other {# variants}}',
    description: "Small text under a test set id in the ingest jobs list on the Test Set - ConfBench extension's page, for a job whose variants were hand-picked. {count} is the number of noise variants, such as 3. The English uses the same word for one and many.",
  },
  colStatus: {
    id: 'extensions.confbenchTestset.jobs.colStatus',
    defaultMessage: 'Status',
    description: "Column header of the ingest jobs list on the Test Set - ConfBench extension's page: the state of the job.",
  },
  colProgress: {
    id: 'extensions.confbenchTestset.jobs.colProgress',
    defaultMessage: 'Progress',
    description: "Column header of the ingest jobs list on the Test Set - ConfBench extension's page: how many documents the job has handled.",
  },
  colIssues: {
    id: 'extensions.confbenchTestset.jobs.colIssues',
    defaultMessage: 'Skipped / failed',
    description: "Column header of the ingest jobs list on the Test Set - ConfBench extension's page: how many documents the job skipped or failed to copy.",
  },
  colStarted: {
    id: 'extensions.confbenchTestset.jobs.colStarted',
    defaultMessage: 'Started',
    description: "Column header of the ingest jobs list on the Test Set - ConfBench extension's page: when the job started.",
  },
  colActions: {
    id: 'extensions.confbenchTestset.jobs.colActions',
    defaultMessage: 'Actions',
    description: "Column header of the ingest jobs list on the Test Set - ConfBench extension's page: buttons for each job.",
  },
  statusStarting: {
    id: 'extensions.confbenchTestset.jobs.status.starting',
    defaultMessage: 'STARTING',
    description: "Status of an ingest job in the Status column on the Test Set - ConfBench extension's page: the job was created and has not begun. The English is the status code, shown as it comes from the server.",
  },
  statusRunning: {
    id: 'extensions.confbenchTestset.jobs.status.running',
    defaultMessage: 'Running',
    description: "Status of an ingest job in the Status column on the Test Set - ConfBench extension's page, next to a status icon: the job is running.",
  },
  statusCompleted: {
    id: 'extensions.confbenchTestset.jobs.status.completed',
    defaultMessage: 'Completed',
    description: "Status of an ingest job in the Status column on the Test Set - ConfBench extension's page, next to a status icon: the job finished successfully.",
  },
  statusFailed: {
    id: 'extensions.confbenchTestset.jobs.status.failed',
    defaultMessage: 'Failed',
    description: "Status of an ingest job in the Status column on the Test Set - ConfBench extension's page, next to a status icon: the job failed.",
  },
  jobDocsInBucket: {
    id: 'extensions.confbenchTestset.jobs.docsInBucket',
    defaultMessage: '{count, plural, one {# documents in bucket} other {# documents in bucket}}',
    description: "Progress cell of a completed ingest job on the Test Set - ConfBench extension's page: {count} is the number of documents now in the test set bucket (the storage), such as 525. The English uses the same word for one and many.",
  },
  jobProgressInfo: {
    id: 'extensions.confbenchTestset.jobs.progressInfo',
    defaultMessage: '{done, number} of {planned, plural, one {# documents} other {# documents}}',
    description: "Text beside the progress bar of a running ingest job on the Test Set - ConfBench extension's page: {done} documents handled so far out of {planned} planned, such as 120 of 525 documents. The English uses the same word for one and many.",
  },
  jobSkipped: {
    id: 'extensions.confbenchTestset.jobs.skipped',
    defaultMessage: '{count, plural, one {# skipped} other {# skipped}}',
    description: "Badge in the Skipped / failed column of the ingest jobs list on the Test Set - ConfBench extension's page: {count} documents were skipped because they were already there, such as 12 skipped. The English uses the same word for one and many.",
  },
  jobFailed: {
    id: 'extensions.confbenchTestset.jobs.failed',
    defaultMessage: '{count, plural, one {# failed} other {# failed}}',
    description: "Red badge in the Skipped / failed column of the ingest jobs list on the Test Set - ConfBench extension's page: {count} documents failed to copy, such as 3 failed. The English uses the same word for one and many.",
  },
  deleteTestSet: {
    id: 'extensions.confbenchTestset.jobs.deleteTestSet',
    defaultMessage: 'Delete test set',
    description: "Link-style button in each row of the ingest jobs list on the Test Set - ConfBench extension's page, and title of the dialog it opens, that deletes the job's test set.",
  },
  runningHeader: {
    id: 'extensions.confbenchTestset.run.header',
    defaultMessage: 'Running a test',
    description: "Heading of the last box on the Test Set - ConfBench extension's page, which explains how to run a test on an ingested test set.",
  },
  runningDescription: {
    id: 'extensions.confbenchTestset.run.description',
    defaultMessage: 'How to evaluate against an ingested ConfBench test set.',
    description: "Text under the heading of the last box on the Test Set - ConfBench extension's page. An ingested test set is one the documents were copied into.",
  },
  runningBody: {
    id: 'extensions.confbenchTestset.run.body',
    defaultMessage: 'Once a job completes, open <b>Test Studio</b> and select the test set (for example <code>{example}</code>). The <b>Configuration version</b> is preselected to <code>{profile}</code> — the Invoice extraction schema this extension installed — because each ConfBench test set records that configuration on itself.',
    description: "Paragraph in the last box on the Test Set - ConfBench extension's page. <b>Test Studio</b> is the name of a web UI screen: use the name the web UI's navigation shows for Test Studio. <b>Configuration version</b> is the name of a field in the web UI's Test Studio, where the user chooses which version of a configuration to test with: use the web UI's own words for it. <code>...</code> wraps technical names; {example} is a test set id and {profile} is a configuration name: keep both as written. Invoice extraction is the type of the configuration's schema.",
  },
  runningNote: {
    id: 'extensions.confbenchTestset.run.note',
    defaultMessage: 'That schema is identical to <code>realkie-fcc-verified</code>, which is what makes accuracy on the degraded variants directly comparable to the clean baseline. You can of course pick a different version to compare configurations against the same documents — activate your own and select it here.',
    description: "Blue notice in the last box on the Test Set - ConfBench extension's page. <code>realkie-fcc-verified</code> is a configuration name; keep it as written. A degraded variant is a version of the documents with noise added. To activate a version is to make it the active one in the web UI's configuration screens.",
  },
  modalDeployHeader: {
    id: 'extensions.confbenchTestset.deployDialog.header',
    defaultMessage: 'Deploy ConfBench test set',
    description: "Title of the confirmation dialog opened by the Deploy test set button on the Test Set - ConfBench extension's page.",
  },
  cancel: {
    id: 'extensions.confbenchTestset.deployDialog.cancel',
    defaultMessage: 'Cancel',
    description: "Button on the Test Set - ConfBench extension's page that closes a confirmation dialog without doing anything.",
  },
  startIngest: {
    id: 'extensions.confbenchTestset.deployDialog.startIngest',
    defaultMessage: 'Start ingest',
    description: "Button of the Deploy dialog on the Test Set - ConfBench extension's page that starts the ingest job.",
  },
  noiseVariants: {
    id: 'extensions.confbenchTestset.deployDialog.noiseVariants',
    defaultMessage: 'Noise variants',
    description: "Label of a figure in the Deploy dialog on the Test Set - ConfBench extension's page: how many noise variants are chosen.",
  },
  deployWarning: {
    id: 'extensions.confbenchTestset.deployDialog.warning',
    defaultMessage: 'This downloads {size} from HuggingFace into your Test Set bucket. Large selections can take a while — the full dataset moves {fullSize} and typically runs for an hour or more. The job continues in the background if you navigate away.',
    description: "Yellow warning in the Deploy dialog on the Test Set - ConfBench extension's page. {size} is the chosen download size with a unit, such as 1.2 GB. {fullSize} is the size of the whole dataset with a unit, such as 32.71 GB. HuggingFace is a product name. Test Set bucket is the storage that holds the web UI's test sets.",
  },
  delete: {
    id: 'extensions.confbenchTestset.deleteDialog.delete',
    defaultMessage: 'Delete',
    description: "Button of the Delete test set dialog on the Test Set - ConfBench extension's page that deletes the test set.",
  },
  deleteBody: {
    id: 'extensions.confbenchTestset.deleteDialog.body',
    defaultMessage: 'Permanently delete <code>{testSetId}</code> — every ingested document and its ground-truth baseline — from the Test Set bucket, and remove it from Test Studio.',
    description: "Text of the Delete test set dialog on the Test Set - ConfBench extension's page. <code>{testSetId}</code> is the id of the test set, such as confbench-light; keep it as written. Test Set bucket is the storage that holds the web UI's test sets. Test Studio is the name of a web UI screen: use the name the web UI's navigation shows for Test Studio.",
  },
  deleteWarning: {
    id: 'extensions.confbenchTestset.deleteDialog.warning',
    defaultMessage: 'Test results that already reference this test set are not deleted, but its documents will no longer be browsable. You can re-ingest later.',
    description: "Yellow warning in the Delete test set dialog on the Test Set - ConfBench extension's page. To re-ingest is to run an ingest job again.",
  },
});

/** Configuration Profile the extension's install created — shown so the admin
 *  knows which configuration to select in Test Studio. See the ui-deployer's
 *  "Config-version naming and Test Studio" note for why this isn't automatic.
 *  One profile per feature: an upgrade cuts a revision of it rather than creating
 *  `confbench-testset-v<version>` afresh, so this no longer varies by version. */
const configProfileName = () => 'confbench-testset';

const TERMINAL = new Set(['COMPLETED', 'FAILED']);

/** A confirmation the page wrote: the message and its values, worded where shown so a language switch rewords it. */
type Notice = { kind: 'started' | 'deleted'; count: number; testSetId: string };

// Backend text with a stable id (feature-api/variants.py): worded by the id; a text the backend sent that is not
// the one known for its id shows as sent.
const TIER_LABELS: Record<string, MessageDescriptor<NoMessageValues>> = {
  clean: messages.tierCleanLabel,
  light: messages.tierLightLabel,
  representative: messages.tierRepresentativeLabel,
  full: messages.tierFullLabel,
};
const TIER_SUMMARIES: Record<string, MessageDescriptor<NoMessageValues>> = {
  clean: messages.tierCleanSummary,
  light: messages.tierLightSummary,
  representative: messages.tierRepresentativeSummary,
  full: messages.tierFullSummary,
};
const VARIANT_NOTES: Record<string, MessageDescriptor<NoMessageValues>> = {
  original: messages.noteOriginal,
  default: messages.noteDefault,
  archetype2: messages.noteArchetype2,
  archetype9: messages.noteArchetype9,
  custom22: messages.noteCustom22,
  custom23: messages.noteCustom23,
  custom15: messages.noteCustom15,
};
const JOB_STATUSES: Record<string, MessageDescriptor<NoMessageValues>> = {
  STARTING: messages.statusStarting,
  RUNNING: messages.statusRunning,
  COMPLETED: messages.statusCompleted,
  FAILED: messages.statusFailed,
};

/** The family default the backend's variant_note() gives a variant with no note of its own. */
const familyNote = (name: string): MessageDescriptor<NoMessageValues> => {
  if (name.startsWith('archetype')) return messages.noteArchetype;
  if (name.startsWith('custom')) return messages.noteCustom;
  return messages.noteOther;
};

/** The worded text when the backend sent the text known for its id; otherwise the text as sent. */
const worded = (text: Text, sent: string, known: MessageDescriptor<NoMessageValues> | undefined): string =>
  known && sent === known.defaultMessage ? text.t(known) : sent;

// The size the page has always quoted for the whole dataset (32.71 GB).
const FULL_DATASET_BYTES = 32.71e9;

// On one line (wrapText={false}), so the jobs table, whose cells wrap, keeps the Status column as
// wide as its status: a wrapping status indicator breaks anywhere in a word (« En cours d’exécu|tion »).
const statusIndicator = (text: Text, status: string) => {
  const label = JOB_STATUSES[status] ? text.t(JOB_STATUSES[status]) : status;
  if (status === 'COMPLETED') return <StatusIndicator type="success" wrapText={false}>{label}</StatusIndicator>;
  if (status === 'FAILED') return <StatusIndicator type="error" wrapText={false}>{label}</StatusIndicator>;
  if (status === 'RUNNING') return <StatusIndicator type="in-progress" wrapText={false}>{label}</StatusIndicator>;
  return <StatusIndicator type="pending" wrapText={false}>{label}</StatusIndicator>;
};

const App: React.FC<FeatureContext> = ({ featureApiEndpoint, getAuthToken, locale }) => {
  const text = useMemo(() => createText(locale), [locale]);
  const [catalog, setCatalog] = useState<VariantCatalog | null>(null);
  const [jobs, setJobs] = useState<IngestJob[]>([]);
  // The caught error itself, worded where shown (errorText), so a language switch rewords it.
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  // Selection state: a tier id, or 'custom' with an explicit variant set.
  const [tier, setTier] = useState<string>('representative');
  const [custom, setCustom] = useState<Set<string>>(new Set());
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState<string | null>(null);

  const endpoint = featureApiEndpoint ?? '';

  const refresh = useCallback(
    async (opts: { quiet?: boolean } = {}) => {
      if (!endpoint) {
        setError(new WordedError(messages.noEndpoint));
        setLoading(false);
        return;
      }
      if (!opts.quiet) setLoading(true);
      try {
        const [cat, jobList] = await Promise.all([
          getCatalog(endpoint, getAuthToken),
          listJobs(endpoint, getAuthToken),
        ]);
        setCatalog(cat);
        setJobs(jobList.jobs ?? []);
        setError(null);
      } catch (exc) {
        setError(exc);
      } finally {
        setLoading(false);
      }
    },
    [endpoint, getAuthToken],
  );

  useEffect(() => {
    void refresh();
  }, [refresh]);

  // Poll while any job is in flight, so progress advances without a manual
  // refresh. Stops as soon as everything is terminal.
  const hasActiveJob = useMemo(
    () => jobs.some((j) => !TERMINAL.has(j.jobStatus)),
    [jobs],
  );
  useEffect(() => {
    if (!hasActiveJob) return undefined;
    const timer = setInterval(() => void refresh({ quiet: true }), 10_000);
    return () => clearInterval(timer);
  }, [hasActiveJob, refresh]);

  // ------------------------------------------------------------------
  // Derived selection totals
  // ------------------------------------------------------------------
  const selectedVariants = useMemo<string[]>(() => {
    if (tier !== 'custom') {
      return catalog?.tiers.find((t) => t.id === tier)?.variants ?? [];
    }
    return [...custom].sort();
  }, [tier, custom, catalog]);

  const selectionTotals = useMemo(() => {
    if (!catalog) return { files: 0, bytes: 0 };
    const byName = new Map(catalog.variants.map((v) => [v.name, v]));
    return selectedVariants.reduce(
      (acc, name) => {
        const v = byName.get(name);
        return v ? { files: acc.files + v.files, bytes: acc.bytes + v.bytes } : acc;
      },
      { files: 0, bytes: 0 },
    );
  }, [catalog, selectedVariants]);

  const targetTestSetId = useMemo(() => {
    if (tier !== 'custom') {
      return catalog?.tiers.find((t) => t.id === tier)?.testSetId ?? '';
    }
    // Mirror the backend's resolve_selection: a hand-picked set that exactly
    // matches a tier targets that tier's test set rather than a near-duplicate.
    const sorted = [...custom].sort().join(',');
    const match = catalog?.tiers.find((t) => [...t.variants].sort().join(',') === sorted);
    return match?.testSetId ?? 'confbench-custom';
  }, [tier, custom, catalog]);

  const alreadyDeployed = (catalog?.deployed ?? {})[targetTestSetId] ?? 0;

  // ------------------------------------------------------------------
  // Actions
  // ------------------------------------------------------------------
  const doStart = useCallback(async () => {
    setConfirming(false);
    setBusy(true);
    setNotice(null);
    try {
      const body = tier === 'custom' ? { variants: selectedVariants } : { tier };
      const job = await startIngest(endpoint, getAuthToken, body);
      setNotice({ kind: 'started', count: job.plannedFiles ?? selectionTotals.files, testSetId: job.testSetId });
      await refresh({ quiet: true });
    } catch (exc) {
      setError(exc);
    } finally {
      setBusy(false);
    }
  }, [endpoint, getAuthToken, tier, selectedVariants, selectionTotals.files, refresh]);

  const doDelete = useCallback(
    async (testSetId: string) => {
      setDeleting(null);
      setBusy(true);
      setNotice(null);
      try {
        const res = await deleteDataset(endpoint, getAuthToken, testSetId);
        setNotice({ kind: 'deleted', count: res.objectsDeleted, testSetId });
        await refresh({ quiet: true });
      } catch (exc) {
        setError(exc);
      } finally {
        setBusy(false);
      }
    },
    [endpoint, getAuthToken, refresh],
  );

  if (loading) {
    return (
      <Box padding="l" textAlign="center">
        <Spinner size="large" />
        <Box variant="p" padding={{ top: 's' }}>
          {text.t(messages.loading)}
        </Box>
      </Box>
    );
  }

  const estimatedStorage = `${text.t(messages.perMonth, {
    amount: formatUsd(text, estimateMonthlyStorageUsd(selectionTotals.bytes)),
  })}`;

  return (
    <SpaceBetween size="l">
      {error !== null && (
        <Alert type="error" dismissible onDismiss={() => setError(null)} header={text.t(messages.errorHeader)}>
          {errorText(text, error)}
        </Alert>
      )}
      {notice && (
        <Alert type="success" dismissible onDismiss={() => setNotice(null)}>
          {text.t(notice.kind === 'started' ? messages.noticeStarted : messages.noticeDeleted, {
            count: notice.count,
            testSetId: notice.testSetId,
          })}
        </Alert>
      )}

      <Container
        header={
          <Header
            variant="h2"
            description={
              <>
                {React.Children.toArray(
                  text.rich(messages.description, {
                    link: (chunks, key) => (
                      <Link key={key} external href="https://huggingface.co/datasets/amazon/ConfBench">
                        {chunks}
                      </Link>
                    ),
                    count: catalog?.totalFiles ?? 0,
                    size: formatBytes(text, catalog?.totalBytes ?? 0),
                  }),
                )}
              </>
            }
          >
            {text.t(messages.chooseSize)}
          </Header>
        }
      >
        <SpaceBetween size="l">
          <Tiles
            value={tier}
            onChange={({ detail }) => setTier(detail.value)}
            columns={2}
            items={[
              ...(catalog?.tiers ?? []).map((t) => ({
                value: t.id,
                label: text.t(messages.tileLabel, {
                  label: worded(text, t.label, TIER_LABELS[t.id]),
                  size: formatBytes(text, t.bytes),
                }),
                description: text.t(messages.tileDescription, {
                  files: t.files,
                  variants: t.variants.length,
                  summary: worded(text, t.summary, TIER_SUMMARIES[t.id]),
                }),
              })),
              {
                value: 'custom',
                label: text.t(messages.customLabel),
                description: text.t(messages.customDescription),
              },
            ]}
          />

          {tier === 'custom' && (
            <ExpandableSection
              defaultExpanded
              headerText={text.t(messages.variantsHeader, {
                selected: custom.size,
                total: catalog?.variants.length ?? 0,
              })}
              headerDescription={text.t(messages.variantsHeaderDescription)}
            >
              <SpaceBetween size="xs">
                <SpaceBetween size="xs" direction="horizontal">
                  <Button
                    onClick={() => setCustom(new Set((catalog?.variants ?? []).map((v) => v.name)))}
                  >
                    {text.t(messages.selectAll)}
                  </Button>
                  <Button onClick={() => setCustom(new Set())}>{text.t(messages.clear)}</Button>
                </SpaceBetween>
                {(catalog?.variants ?? []).map((v) => (
                  <Checkbox
                    key={v.name}
                    checked={custom.has(v.name)}
                    onChange={({ detail }) => {
                      const next = new Set(custom);
                      if (detail.checked) next.add(v.name);
                      else next.delete(v.name);
                      setCustom(next);
                    }}
                  >
                    <Box variant="span">
                      {React.Children.toArray(
                        text.rich(messages.variantRow, {
                          b: (chunks, key) => <strong key={key}>{chunks}</strong>,
                          hint: (chunks, key) => (
                            <Box key={key} variant="span" color="text-status-inactive">
                              {chunks}
                            </Box>
                          ),
                          name: v.name,
                          size: formatBytes(text, v.bytes),
                          files: v.files,
                          note: worded(text, v.note, VARIANT_NOTES[v.name] ?? familyNote(v.name)),
                        }),
                      )}
                    </Box>
                  </Checkbox>
                ))}
              </SpaceBetween>
            </ExpandableSection>
          )}

          <ColumnLayout columns={4} variant="text-grid">
            <KeyValuePairs
              items={[{ label: text.t(messages.documents), value: text.number(selectionTotals.files) }]}
            />
            <KeyValuePairs
              items={[{ label: text.t(messages.downloadSize), value: formatBytes(text, selectionTotals.bytes) }]}
            />
            <KeyValuePairs items={[{ label: text.t(messages.estStorage), value: estimatedStorage }]} />
            <KeyValuePairs items={[{ label: text.t(messages.testSet), value: targetTestSetId || '—' }]} />
          </ColumnLayout>

          <Box variant="small" color="text-status-inactive">
            {text.t(messages.storageEstimate, { price: text.fixed(estimateMonthlyStorageUsd(1e9), 3) })}
          </Box>

          {alreadyDeployed > 0 && (
            <Alert type="info" header={text.t(messages.alreadyHeader, { testSetId: targetTestSetId })}>
              {text.t(messages.alreadyBody, { count: alreadyDeployed })}
            </Alert>
          )}

          <SpaceBetween size="xs" direction="horizontal">
            <Button
              variant="primary"
              disabled={busy || selectedVariants.length === 0}
              loading={busy}
              onClick={() => setConfirming(true)}
            >
              {text.t(messages.deploy)}
            </Button>
            <Button disabled={busy} onClick={() => void refresh()}>
              {text.t(messages.refresh)}
            </Button>
          </SpaceBetween>
        </SpaceBetween>
      </Container>

      <Container
        header={
          <Header
            variant="h2"
            description={text.t(messages.jobsDescription)}
            counter={jobs.length ? `(${text.number(jobs.length)})` : undefined}
          >
            {text.t(messages.jobsHeader)}
          </Header>
        }
      >
        <Table
          variant="embedded"
          wrapLines
          items={jobs}
          empty={
            <Box textAlign="center" padding="m" color="text-status-inactive">
              {React.Children.toArray(
                text.rich(messages.jobsEmpty, { b: (chunks, key) => <b key={key}>{chunks}</b> }),
              )}
            </Box>
          }
          columnDefinitions={[
            {
              id: 'testSet',
              header: text.t(messages.testSet),
              cell: (j) => (
                <SpaceBetween size="xxs">
                  <Box variant="strong">{j.testSetId}</Box>
                  <Box variant="small" color="text-status-inactive">
                    {j.tier === 'custom'
                      ? text.t(messages.jobCustomVariants, { count: j.variants?.length ?? 0 })
                      : j.tier && TIER_LABELS[j.tier]
                        ? text.t(TIER_LABELS[j.tier])
                        : j.tier}
                  </Box>
                </SpaceBetween>
              ),
            },
            { id: 'status', header: text.t(messages.colStatus), cell: (j) => statusIndicator(text, j.jobStatus) },
            {
              id: 'progress',
              header: text.t(messages.colProgress),
              cell: (j) => {
                const planned = j.plannedFiles ?? 0;
                const done = (j.filesUploaded ?? 0) + (j.filesSkipped ?? 0) + (j.filesFailed ?? 0);
                if (j.jobStatus === 'COMPLETED') {
                  return (
                    <Box variant="span">
                      {text.t(messages.jobDocsInBucket, { count: j.filesInBucket ?? j.filesUploaded ?? 0 })}
                    </Box>
                  );
                }
                if (!planned) return <Box variant="span">—</Box>;
                return (
                  <ProgressBar
                    value={Math.min(100, Math.round((done / planned) * 100))}
                    additionalInfo={text.t(messages.jobProgressInfo, { done, planned })}
                    variant="key-value"
                  />
                );
              },
            },
            {
              id: 'issues',
              header: text.t(messages.colIssues),
              cell: (j) => {
                const skipped = j.filesSkipped ?? 0;
                const failed = j.filesFailed ?? 0;
                if (!skipped && !failed) return <Box variant="span">—</Box>;
                return (
                  <SpaceBetween size="xxs" direction="horizontal">
                    {skipped > 0 && <Badge>{text.t(messages.jobSkipped, { count: skipped })}</Badge>}
                    {failed > 0 && <Badge color="red">{text.t(messages.jobFailed, { count: failed })}</Badge>}
                  </SpaceBetween>
                );
              },
            },
            {
              id: 'started',
              header: text.t(messages.colStarted),
              cell: (j) => (j.createdAt ? text.date(j.createdAt) : '—'),
            },
            {
              id: 'actions',
              header: text.t(messages.colActions),
              cell: (j) => (
                <Button
                  variant="inline-link"
                  disabled={busy || !TERMINAL.has(j.jobStatus)}
                  onClick={() => setDeleting(j.testSetId)}
                >
                  {text.t(messages.deleteTestSet)}
                </Button>
              ),
            },
          ]}
        />
      </Container>

      <Container
        header={
          <Header variant="h2" description={text.t(messages.runningDescription)}>
            {text.t(messages.runningHeader)}
          </Header>
        }
      >
        <SpaceBetween size="s">
          <Box variant="p">
            {React.Children.toArray(
              text.rich(messages.runningBody, {
                b: (chunks, key) => <b key={key}>{chunks}</b>,
                code: (chunks, key) => (
                  <Box key={key} variant="code">
                    {chunks}
                  </Box>
                ),
                example: 'confbench-representative',
                profile: configProfileName(),
              }),
            )}
          </Box>
          <Alert type="info">
            {React.Children.toArray(
              text.rich(messages.runningNote, {
                code: (chunks, key) => (
                  <Box key={key} variant="code">
                    {chunks}
                  </Box>
                ),
              }),
            )}
          </Alert>
        </SpaceBetween>
      </Container>

      <Modal
        visible={confirming}
        onDismiss={() => setConfirming(false)}
        header={text.t(messages.modalDeployHeader)}
        footer={
          <Box float="right">
            <SpaceBetween size="xs" direction="horizontal">
              <Button variant="link" onClick={() => setConfirming(false)}>
                {text.t(messages.cancel)}
              </Button>
              <Button variant="primary" loading={busy} onClick={() => void doStart()}>
                {text.t(messages.startIngest)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          <KeyValuePairs
            columns={2}
            items={[
              { label: text.t(messages.testSet), value: targetTestSetId },
              { label: text.t(messages.noiseVariants), value: text.number(selectedVariants.length) },
              { label: text.t(messages.documents), value: text.number(selectionTotals.files) },
              { label: text.t(messages.downloadSize), value: formatBytes(text, selectionTotals.bytes) },
              { label: text.t(messages.estStorage), value: estimatedStorage },
            ]}
          />
          <Alert type="warning">
            {text.t(messages.deployWarning, {
              size: formatBytes(text, selectionTotals.bytes),
              fullSize: formatBytes(text, FULL_DATASET_BYTES),
            })}
          </Alert>
        </SpaceBetween>
      </Modal>

      <Modal
        visible={deleting !== null}
        onDismiss={() => setDeleting(null)}
        header={text.t(messages.deleteTestSet)}
        footer={
          <Box float="right">
            <SpaceBetween size="xs" direction="horizontal">
              <Button variant="link" onClick={() => setDeleting(null)}>
                {text.t(messages.cancel)}
              </Button>
              <Button
                variant="primary"
                loading={busy}
                onClick={() => deleting && void doDelete(deleting)}
              >
                {text.t(messages.delete)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          <Box variant="p">
            {React.Children.toArray(
              text.rich(messages.deleteBody, {
                code: (chunks, key) => (
                  <Box key={key} variant="code">
                    {chunks}
                  </Box>
                ),
                testSetId: deleting ?? '',
              }),
            )}
          </Box>
          <Alert type="warning">{text.t(messages.deleteWarning)}</Alert>
        </SpaceBetween>
      </Modal>
    </SpaceBetween>
  );
};

export default App;
