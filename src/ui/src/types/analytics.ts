// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import type { NoMessageValues, TypedMessageDescriptor } from 'react-intl';

import type { UiError } from '../hooks/utils/graphql-error';

/**
 * An error on the agents page: the server's or a thrown error's text, with its codes worded in the
 * UI's language when it is caught, or
 * one of the page's messages or an error the UI raised (UiError), formatted at render so it follows
 * a language switch. `detail` is the thrown error's own text, for the message's `{error}`.
 */
export type AnalyticsError =
  | string
  | UiError
  | { message: TypedMessageDescriptor<NoMessageValues> }
  | { message: TypedMessageDescriptor<{ readonly error: string }>; detail: string };

export interface AnalyticsState {
  queryText: string;
  currentInputText: string;
  jobId: string | null;
  jobStatus: string | null;
  jobResult: unknown;
  agentMessages: unknown;
  error: AnalyticsError | null;
  isSubmitting: boolean;
  subscription: unknown;
}

export interface AnalyticsContextValue {
  analyticsState: AnalyticsState;
  updateAnalyticsState: (updates: Partial<AnalyticsState>) => void;
  resetAnalyticsState: () => void;
  clearAnalyticsResults: () => void;
}
