// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// What a Discovery screen has to say, kept as data until it is drawn. An error or a progress text
// stored in state as a formatted string stays in the language it was formatted in; stored as a
// `Said` (the message and its values), it is formatted at render and follows a language switch.
// A value of a message may itself be a `Said` (an error naming its cause) or text received from
// the server, which is shown as received.

import { createIntl, type IntlShape, type MessageDescriptor } from 'react-intl';

type SaidValue = string | number | Said;

export interface Said {
  readonly descriptor: MessageDescriptor;
  readonly values?: Readonly<Record<string, SaidValue>>;
}

/** What to say: a message and its values. */
export const say = (descriptor: MessageDescriptor, values?: Readonly<Record<string, SaidValue>>): Said => ({ descriptor, values });

const isSaid = (value: unknown): value is Said => typeof value === 'object' && value !== null && 'descriptor' in value;

/** The text of `said` (or `text` received from the server, as it is) in the language of `intl`. */
export const formatSaid = (intl: IntlShape, said: Said | string): string => {
  if (typeof said === 'string') return said;
  const values = Object.fromEntries(
    Object.entries(said.values ?? {}).map(([name, value]) => [name, isSaid(value) ? formatSaid(intl, value) : value]),
  );
  return intl.formatMessage(said.descriptor, values);
};

const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

/** An Error that knows what to say: its `message` is the English, and a screen formats `said` in its own language. */
export class SaidError extends Error {
  readonly said: Said;

  constructor(said: Said) {
    super(formatSaid(englishIntl, said));
    this.name = 'SaidError';
    this.said = said;
  }
}

/** What an error says: its `said` when it has one, otherwise its own message as received. */
export const saidOfError = (error: unknown): Said | string =>
  error instanceof SaidError ? error.said : error instanceof Error ? error.message : String(error);
