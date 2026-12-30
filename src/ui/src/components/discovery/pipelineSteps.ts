// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The steps of the multi-document discovery pipeline, in order. The Discovery list
// (MultiDocDiscoveryPanel) and the Discovery job page (DiscoveryJobDetails) both show them,
// so the labels are declared once here.

import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

/** The pipeline's step keys as the server sends them, in the order the pipeline runs them. */
export const PIPELINE_STEP_KEYS = ['QUEUED', 'PREPARING', 'EMBEDDING', 'CLUSTERING', 'ANALYZING', 'COMPLETED'] as const;

const stepMessages = defineMessages<{
  QUEUED: NoMessageValues;
  PREPARING: NoMessageValues;
  EMBEDDING: NoMessageValues;
  CLUSTERING: NoMessageValues;
  ANALYZING: NoMessageValues;
  COMPLETED: NoMessageValues;
}>({
  QUEUED: {
    id: 'discovery.pipeline.queued',
    defaultMessage: 'Queued',
    description:
      'Multi-document discovery pipeline step: the job is waiting to start. Shown as a step label and in the Current Step column.',
  },
  PREPARING: {
    id: 'discovery.pipeline.listingDocuments',
    defaultMessage: 'Listing Documents',
    description:
      'Multi-document discovery pipeline step: the job is listing the documents to analyze. Shown as a step label and in the Current Step column.',
  },
  EMBEDDING: {
    id: 'discovery.pipeline.generatingEmbeddings',
    defaultMessage: 'Generating Embeddings',
    description:
      'Multi-document discovery pipeline step: the job is computing embeddings (numeric representations) of the documents. Shown as a step label and in the Current Step column.',
  },
  CLUSTERING: {
    id: 'discovery.pipeline.clusteringDocuments',
    defaultMessage: 'Clustering Documents',
    description:
      'Multi-document discovery pipeline step: the job is grouping similar documents into clusters. Shown as a step label and in the Current Step column.',
  },
  ANALYZING: {
    id: 'discovery.pipeline.analyzingClusters',
    defaultMessage: 'Analyzing Clusters',
    description:
      'Multi-document discovery pipeline step: the job is analyzing each cluster to generate a JSON Schema. Shown as a step label and in the Current Step column.',
  },
  COMPLETED: {
    id: 'discovery.pipeline.complete',
    defaultMessage: 'Complete',
    description:
      'Multi-document discovery pipeline step: the job has finished. Shown as the last step label and in the Current Step column.',
  },
});

/** The label of a pipeline step in the UI's language; undefined for a key that is not a step. */
export const pipelineStepLabel = (intl: IntlShape, key: string | undefined): string | undefined =>
  key && Object.hasOwn(stepMessages, key) ? intl.formatMessage(stepMessages[key as keyof typeof stepMessages]) : undefined;
