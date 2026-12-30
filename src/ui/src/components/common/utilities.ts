// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { createIntl, defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

export const getTimestampStr = (): string => {
  const now = new Date();
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  const hour = String(now.getHours()).padStart(2, '0');
  const minute = String(now.getMinutes()).padStart(2, '0');
  const second = String(now.getSeconds()).padStart(2, '0');
  const millisecond = String(now.getMilliseconds()).padStart(3, '0');
  const formattedDate = `${year}-${month}-${day}-${hour}:${minute}:${second}.${millisecond}`;
  return formattedDate;
};

/** Words the English form for a caller that passes no `intl`, as `describeApiError` does. */
const englishIntl = createIntl({ locale: 'en', defaultLocale: 'en' });

const jsonErrorMessages = defineMessages<{
  invalidCharacter: { readonly token: string; readonly position: string };
  invalidSyntax: NoMessageValues;
  incomplete: NoMessageValues;
  invalidPropertyName: NoMessageValues;
  invalidString: NoMessageValues;
}>({
  invalidCharacter: {
    id: 'common.jsonError.invalidCharacter',
    defaultMessage: "Invalid character ''{token}'' found at position {position}. Check for missing quotes, commas, or brackets.",
    description:
      'Error shown when a JSON file the user chose cannot be read. {token} is the offending character, shown between single quotes; {position} is its position in the file, counted in characters from 0.',
  },
  invalidSyntax: {
    id: 'common.jsonError.invalidSyntax',
    defaultMessage: 'Invalid JSON syntax. Check for missing quotes, commas, or brackets.',
    description: 'Error shown when a JSON file the user chose cannot be read because its syntax is wrong.',
  },
  incomplete: {
    id: 'common.jsonError.incomplete',
    defaultMessage: 'Incomplete JSON file. The file appears to be cut off or missing closing brackets.',
    description: 'Error shown when a JSON file the user chose ends before its structure is complete.',
  },
  invalidPropertyName: {
    id: 'common.jsonError.invalidPropertyName',
    defaultMessage: 'Invalid property name. Property names must be enclosed in double quotes.',
    description: 'Error shown when a JSON file the user chose has a property name without double quotes.',
  },
  invalidString: {
    id: 'common.jsonError.invalidString',
    defaultMessage: 'Invalid string format. Check for unescaped quotes or missing commas between properties.',
    description: 'Error shown when a JSON file the user chose has a string where the syntax does not allow one.',
  },
});

/**
 * A readable reason a JSON file does not parse. Worded with `intl` when the caller has one; a
 * caller that passes none gets today's English. The parser's own message, matched below and
 * returned as is when nothing matches, is the browser's English text.
 */
export const getJsonValidationError = (
  error: { message?: string; toString: () => string },
  intl: Pick<IntlShape, 'formatMessage'> = englishIntl,
): string => {
  const message = error.message || error.toString();

  // Common JSON syntax errors with user-friendly messages
  if (message.includes('Unexpected token')) {
    const match = message.match(/Unexpected token (.+?) in JSON at position (\d+)/);
    if (match) {
      const [, captured, position] = match;
      // Some parsers quote the token themselves ("Unexpected token '}' in JSON at position 12"), others do not
      // ("Unexpected token } in JSON at position 12"); the message puts its own quotes around it, so a pair the
      // token carries is dropped and each language shows one pair.
      const quoted = captured.length >= 3 && (captured[0] === "'" || captured[0] === '"') && captured.endsWith(captured[0]);
      const token = quoted ? captured.slice(1, -1) : captured;
      return intl.formatMessage(jsonErrorMessages.invalidCharacter, { token, position });
    }
    return intl.formatMessage(jsonErrorMessages.invalidSyntax);
  }

  if (message.includes('Unexpected end of JSON input')) {
    return intl.formatMessage(jsonErrorMessages.incomplete);
  }

  if (message.includes('Expected property name or')) {
    return intl.formatMessage(jsonErrorMessages.invalidPropertyName);
  }

  if (message.includes('Unexpected string in JSON')) {
    return intl.formatMessage(jsonErrorMessages.invalidString);
  }

  // Return the original message if we can't provide a better one
  return message;
};
