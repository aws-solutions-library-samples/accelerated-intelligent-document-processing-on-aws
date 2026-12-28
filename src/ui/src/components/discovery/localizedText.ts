// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// What a Discovery screen has to say, kept as data until it is drawn. An error or a progress text
// stored in state as a formatted string stays in the language it was formatted in; stored as a
// `Said` (the message and its values), it is formatted at render and follows a language switch.
// A value of a message may itself be a `Said` (an error naming its cause) or text received from
// the server, which is shown as received.

import { type IntlShape, type MessageDescriptor } from 'react-intl';
import { describeServerText, extractGraphQLErrorMessage, UiError } from '../../hooks/utils/graphql-error';

/** A text that needs the language of the screen to be made, such as a JSON error read from the parser's own message. */
type SaidLater = (intl: IntlShape) => string;
type SaidValue = string | number | Said | SaidLater;

export interface Said {
  readonly descriptor: MessageDescriptor;
  readonly values?: Readonly<Record<string, SaidValue>>;
}

/** What to say: a message and its values. */
export const say = (descriptor: MessageDescriptor, values?: Readonly<Record<string, SaidValue>>): Said => ({ descriptor, values });

const isSaid = (value: unknown): value is Said => typeof value === 'object' && value !== null && 'descriptor' in value;

const formatValue = (intl: IntlShape, value: SaidValue): string | number =>
  isSaid(value)
    ? formatSaid(intl, value)
    : typeof value === 'function'
      ? value(intl)
      : typeof value === 'string'
        ? describeServerText(value, intl)
        : value;

/**
 * The text of `said` in the language of `intl`. A string, as the whole or as a value, is text received from the server:
 * its codes and its generic error are worded, any other line is shown as received.
 */
export const formatSaid = (intl: IntlShape, said: Said | string): string => {
  if (typeof said === 'string') return describeServerText(said, intl);
  const values = Object.fromEntries(Object.entries(said.values ?? {}).map(([name, value]) => [name, formatValue(intl, value)]));
  return intl.formatMessage(said.descriptor, values);
};

/** What an error says: a `UiError`'s descriptor and values, otherwise its text as sent (an Amplify `{ errors }` rejection too). */
export const saidOfError = (error: unknown): Said | string =>
  error instanceof UiError ? say(error.descriptor, error.values) : extractGraphQLErrorMessage(error);
