// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * A test run's status, as the user reads it. The status itself is the backend's value
 * (`idp_common.testrun_status`), compared and filtered as it is; its display is translated,
 * and a list or column of statuses is ordered by that display text. A value this list does
 * not know is shown as it is.
 */

import React, { useCallback } from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

const messages = defineMessages<{
  QUEUED: NoMessageValues;
  RUNNING: NoMessageValues;
  EVALUATING: NoMessageValues;
  COMPLETE: NoMessageValues;
  PARTIAL_COMPLETE: NoMessageValues;
  FAILED: NoMessageValues;
  ABORTED: NoMessageValues;
}>({
  QUEUED: {
    id: 'testStudio.runStatus.queued',
    defaultMessage: 'QUEUED',
    description: 'Status of a Test Studio test run, in a badge or the Status column: the run waits for its documents to start.',
  },
  RUNNING: {
    id: 'testStudio.runStatus.running',
    defaultMessage: 'RUNNING',
    description: 'Status of a Test Studio test run, in a badge or the Status column: its documents are being processed.',
  },
  EVALUATING: {
    id: 'testStudio.runStatus.evaluating',
    defaultMessage: 'EVALUATING',
    description:
      'Status of a Test Studio test run, in a badge or the Status column: its documents are processed and being scored against the labels.',
  },
  COMPLETE: {
    id: 'testStudio.runStatus.complete',
    defaultMessage: 'COMPLETE',
    description: 'Status of a Test Studio test run, in a badge or the Status column: every document was processed and scored.',
  },
  PARTIAL_COMPLETE: {
    id: 'testStudio.runStatus.partialComplete',
    defaultMessage: 'PARTIAL_COMPLETE',
    description:
      'Status of a Test Studio test run, in a badge or the Status column: the run finished, but some of its documents failed. Shown in capitals in English; translate as a short status.',
  },
  FAILED: {
    id: 'testStudio.runStatus.failed',
    defaultMessage: 'FAILED',
    description: 'Status of a Test Studio test run, in a badge or the Status column: the run failed.',
  },
  ABORTED: {
    id: 'testStudio.runStatus.aborted',
    defaultMessage: 'ABORTED',
    description: 'Status of a Test Studio test run, in a badge or the Status column: a user stopped the run.',
  },
});

const isKnownStatus = (status: string): status is keyof typeof messages => Object.prototype.hasOwnProperty.call(messages, status);

/** The run status as display text: a known value translated, any other value as it is. */
export const useTestRunStatusLabel = (): ((status: string | null | undefined) => string) => {
  const intl = useIntl();
  // Stable per locale, so a memo that depends on it recomputes only when the language changes.
  return useCallback(
    (status: string | null | undefined): string => {
      if (!status) return '';
      return isKnownStatus(status) ? intl.formatMessage(messages[status]) : status;
    },
    [intl],
  );
};

const TestRunStatusLabel = ({ status }: { status: string | null | undefined }): React.JSX.Element => {
  const label = useTestRunStatusLabel();
  return <>{label(status)}</>;
};

export default TestRunStatusLabel;
