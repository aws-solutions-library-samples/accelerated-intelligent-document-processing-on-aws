// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import type { IntlShape } from 'react-intl';

import { describeServerText, UiError } from '../hooks/utils/graphql-error';

interface GraphQLError {
  message?: string;
  errors?: { message?: string }[];
}

// `Unknown error` is English by design: it stands where the server's own English error text goes (docs/web-ui.md, What stays English).
const errorTextAsSent = (err: unknown): string => {
  if (err instanceof Error) return err.message;
  const gqlErr = err as GraphQLError;
  return gqlErr?.message || gqlErr?.errors?.[0]?.message || JSON.stringify(err) || 'Unknown error';
};

// With `intl`, the text is for the screen, in the UI's language: an error the UI raised itself (`UiError`)
// is worded with `wordedWith`, and the server's text through `describeServerText`. Without `intl`, it is
// as raised or as sent, the form a caller that reads a code out of it needs.
export const getErrorMessage = (err: unknown, intl?: Pick<IntlShape, 'formatMessage'>): string => {
  if (intl && err instanceof UiError) return err.wordedWith(intl);
  const text = errorTextAsSent(err);
  return intl ? describeServerText(text, intl) : text;
};
