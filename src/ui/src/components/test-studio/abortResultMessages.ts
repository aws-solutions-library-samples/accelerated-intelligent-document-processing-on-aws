// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { defineMessages, type IntlShape } from 'react-intl';

import { extractGraphQLErrorMessage } from '../../hooks/utils/graphql-error';

/** The fields of an abortTestRuns result the Test Studio list displays. */
export interface AbortTestRunsResult {
  success: boolean;
  message?: string | null;
  abortedCount: number;
  failedCount: number;
  errors?: (string | null)[] | null;
}

const messages = defineMessages<{
  aborted: { readonly aborted: number };
  abortedWithFailures: { readonly aborted: number; readonly failed: number };
  incomplete: { readonly details: string };
}>({
  aborted: {
    id: 'testStudio.resultsList.aborted',
    defaultMessage: '{aborted, plural, one {Successfully aborted # test run} other {Successfully aborted # test runs}}',
    description: 'Success notice on the Test Studio results list after the selected test runs were aborted. {aborted} is how many.',
  },
  abortedWithFailures: {
    id: 'testStudio.resultsList.abortedWithFailures',
    defaultMessage:
      '{aborted, plural, one {Successfully aborted # test run} other {Successfully aborted # test runs}}, {failed, number} failed',
    description:
      'Success notice on the Test Studio results list after an abort, when some of the selected test runs could not be aborted. {aborted} is how many were aborted and {failed} how many could not be.',
  },
  incomplete: {
    id: 'testStudio.resultsList.abortIncomplete',
    defaultMessage: 'The abort could not confirm that every document stopped, so some may still be processing. {details}',
    description:
      'Warning on the Test Studio results list after an abort that could not confirm every document of the runs stopped. The runs are still marked aborted. {details} is the per-run detail the server sent, in English, shown as it is.',
  },
});

/**
 * What to show after a successful abort: a success line, plus a warning when the
 * abort could not confirm that every document stopped (#1609). The run is still
 * marked ABORTED in that case, so it is a success, but the documents named in
 * `errors` may still be processing and the user must not be told otherwise.
 *
 * Both lines are in the UI's language; the per-run detail in the warning is the
 * server's own text, with the codes it starts a line with worded (`extractGraphQLErrorMessage`).
 */
export const abortSuccessMessages = (result: AbortTestRunsResult, intl: IntlShape): { success: string; warning: string | null } => {
  const { abortedCount, failedCount } = result;
  const success =
    failedCount > 0
      ? intl.formatMessage(messages.abortedWithFailures, { aborted: abortedCount, failed: failedCount })
      : intl.formatMessage(messages.aborted, { aborted: abortedCount });
  const errors = (result.errors ?? []).filter((e): e is string => Boolean(e));
  const warning =
    errors.length > 0
      ? intl.formatMessage(messages.incomplete, { details: errors.map((e) => extractGraphQLErrorMessage(e, intl)).join(' ') })
      : null;
  return { success, warning };
};
