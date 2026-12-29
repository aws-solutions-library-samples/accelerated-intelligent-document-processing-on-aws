// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

/**
 * A document's evaluation status as its label. The status is the value the backend stores on the
 * document (`EvaluationStatus`): the evaluation step writes `RUNNING`, `COMPLETED`, `FAILED`,
 * `NO_BASELINE`, `TIMED_OUT` and `DISABLED`, and the baseline copy writes `BASELINE_COPYING`,
 * `BASELINE_AVAILABLE` and `BASELINE_ERROR`.
 *
 * English is the stored value itself, so the English screen reads like the CLI and the SDK; a
 * translation spells it out as a short label. A value this map does not know is shown as stored in
 * every language. A colour or an icon stays keyed by the stored value, never by this label.
 */
const evaluationStatusMessages = defineMessages<Record<string, NoMessageValues>>({
  COMPLETED: {
    id: 'documents.evaluationStatus.completed',
    defaultMessage: 'COMPLETED',
    description:
      'Evaluation status of a document as stored, in the Evaluation column of the Document List and in the Evaluation field of the document page. English shows the stored value; a translation spells it out as a short readable label. COMPLETED: the evaluation finished and compared the document with its baseline.',
  },
  NO_BASELINE: {
    id: 'documents.evaluationStatus.noBaseline',
    defaultMessage: 'NO_BASELINE',
    description:
      'Evaluation status of a document as stored, in the Evaluation column of the Document List and in the Evaluation field of the document page. English shows the stored value; a translation spells it out as a short readable label. NO_BASELINE: the document has no baseline to compare with, so nothing was evaluated.',
  },
  DISABLED: {
    id: 'documents.evaluationStatus.disabled',
    defaultMessage: 'DISABLED',
    description:
      'Evaluation status of a document as stored, in the Evaluation column of the Document List and in the Evaluation field of the document page. English shows the stored value; a translation spells it out as a short readable label. DISABLED: evaluation was switched off in the configuration the document was processed with.',
  },
  BASELINE_AVAILABLE: {
    id: 'documents.evaluationStatus.baselineAvailable',
    defaultMessage: 'BASELINE_AVAILABLE',
    description:
      "Evaluation status of a document as stored, in the Evaluation column of the Document List and in the Evaluation field of the document page. English shows the stored value; a translation spells it out as a short readable label. BASELINE_AVAILABLE: the document's results were copied to the baseline and can be compared with.",
  },
  BASELINE_COPYING: {
    id: 'documents.evaluationStatus.baselineCopying',
    defaultMessage: 'BASELINE_COPYING',
    description:
      "Evaluation status of a document as stored, in the Evaluation column of the Document List and in the Evaluation field of the document page. English shows the stored value; a translation spells it out as a short readable label. BASELINE_COPYING: the document's results are being copied to the baseline.",
  },
  BASELINE_ERROR: {
    id: 'documents.evaluationStatus.baselineError',
    defaultMessage: 'BASELINE_ERROR',
    description:
      "Evaluation status of a document as stored, in the Evaluation column of the Document List and in the Evaluation field of the document page. English shows the stored value; a translation spells it out as a short readable label. BASELINE_ERROR: copying the document's results to the baseline failed.",
  },
  FAILED: {
    id: 'documents.evaluationStatus.failed',
    defaultMessage: 'FAILED',
    description:
      'Evaluation status of a document as stored, in the Evaluation column of the Document List and in the Evaluation field of the document page. English shows the stored value; a translation spells it out as a short readable label. FAILED: the evaluation step failed.',
  },
  TIMED_OUT: {
    id: 'documents.evaluationStatus.timedOut',
    defaultMessage: 'TIMED_OUT',
    description:
      'Evaluation status of a document as stored, in the Evaluation column of the Document List and in the Evaluation field of the document page. English shows the stored value; a translation spells it out as a short readable label. TIMED_OUT: the evaluation step ran out of time.',
  },
  RUNNING: {
    id: 'documents.evaluationStatus.running',
    defaultMessage: 'RUNNING',
    description:
      'Evaluation status of a document as stored, in the Evaluation column of the Document List and in the Evaluation field of the document page. English shows the stored value; a translation spells it out as a short readable label. RUNNING: the evaluation step is running.',
  },
});

/** The status as shown: its message for a stored value the map holds, the value as it is for any other. */
export const evaluationStatusLabel = (status: string, intl: Pick<IntlShape, 'formatMessage'>): string =>
  Object.hasOwn(evaluationStatusMessages, status) ? intl.formatMessage(evaluationStatusMessages[status]) : status;
