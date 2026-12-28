// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

// One message per fine-tuning job status the pages know, whose English IS the stored value, so the
// UI reads like the CLI and the SDK; a translation may spell it out. They cover every value of the
// API's FinetuningJobStatus enum (nested/api-resolvers/src/api/schema.graphql), PENDING and STOPPING
// included, and the older stored values; a status not listed here (a newer server's) shows as stored.
const statusMessages = defineMessages<{
  PENDING: NoMessageValues;
  COMPLETED: NoMessageValues;
  IN_PROGRESS: NoMessageValues;
  TRAINING: NoMessageValues;
  CREATING: NoMessageValues;
  DEPLOYING: NoMessageValues;
  DEPLOYED: NoMessageValues;
  IN_SERVICE: NoMessageValues;
  GENERATING_DATA: NoMessageValues;
  VALIDATING: NoMessageValues;
  FAILED: NoMessageValues;
  ERROR: NoMessageValues;
  STOPPING: NoMessageValues;
  STOPPED: NoMessageValues;
  CANCELLED: NoMessageValues;
}>({
  PENDING: {
    id: 'customModels.status.pending',
    defaultMessage: 'PENDING',
    description:
      'Fine-tuning job status PENDING as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  COMPLETED: {
    id: 'customModels.status.completed',
    defaultMessage: 'COMPLETED',
    description:
      'Fine-tuning job status COMPLETED as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  IN_PROGRESS: {
    id: 'customModels.status.inProgress',
    defaultMessage: 'IN_PROGRESS',
    description:
      'Fine-tuning job status IN_PROGRESS as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  TRAINING: {
    id: 'customModels.status.training',
    defaultMessage: 'TRAINING',
    description:
      'Fine-tuning job status TRAINING as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  CREATING: {
    id: 'customModels.status.creating',
    defaultMessage: 'CREATING',
    description:
      'Fine-tuning job status CREATING as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  DEPLOYING: {
    id: 'customModels.status.deploying',
    defaultMessage: 'DEPLOYING',
    description:
      'Fine-tuning job status DEPLOYING as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  DEPLOYED: {
    id: 'customModels.status.deployed',
    defaultMessage: 'DEPLOYED',
    description:
      'Fine-tuning job status DEPLOYED as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  IN_SERVICE: {
    id: 'customModels.status.inService',
    defaultMessage: 'IN_SERVICE',
    description:
      'Fine-tuning job status IN_SERVICE as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  GENERATING_DATA: {
    id: 'customModels.status.generatingData',
    defaultMessage: 'GENERATING_DATA',
    description:
      'Fine-tuning job status GENERATING_DATA as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  VALIDATING: {
    id: 'customModels.status.validating',
    defaultMessage: 'VALIDATING',
    description:
      'Fine-tuning job status VALIDATING as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  FAILED: {
    id: 'customModels.status.failed',
    defaultMessage: 'FAILED',
    description:
      'Fine-tuning job status FAILED as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  ERROR: {
    id: 'customModels.status.error',
    defaultMessage: 'ERROR',
    description:
      'Fine-tuning job status ERROR as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  STOPPING: {
    id: 'customModels.status.stopping',
    defaultMessage: 'STOPPING',
    description:
      'Fine-tuning job status STOPPING as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  STOPPED: {
    id: 'customModels.status.stopped',
    defaultMessage: 'STOPPED',
    description:
      'Fine-tuning job status STOPPED as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
  CANCELLED: {
    id: 'customModels.status.cancelled',
    defaultMessage: 'CANCELLED',
    description:
      'Fine-tuning job status CANCELLED as stored, shown in a badge or status indicator. English shows the stored value; a translation may spell it out.',
  },
});

/** The label of a fine-tuning job status in the UI's language; the stored value when there is none. */
export const jobStatusLabel = (intl: IntlShape, status: string | null | undefined): string => {
  if (status && Object.hasOwn(statusMessages, status)) {
    return intl.formatMessage(statusMessages[status as keyof typeof statusMessages]);
  }
  return status ?? '';
};
