// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The JSON parse error texts: without an `intl` they are today's English, apostrophes included;
 * with one they come from its catalog.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import { getJsonValidationError } from '../utilities';

const err = (message: string) => ({ message, toString: () => message });

describe('getJsonValidationError', () => {
  it.each([
    // The parser's text already quotes the token, so today's text shows it between two pairs of quotes.
    [
      "Unexpected token '}' in JSON at position 12",
      "Invalid character ''}'' found at position 12. Check for missing quotes, commas, or brackets.",
    ],
    ['Unexpected token }', 'Invalid JSON syntax. Check for missing quotes, commas, or brackets.'],
    ['Unexpected end of JSON input', 'Incomplete JSON file. The file appears to be cut off or missing closing brackets.'],
    ['Expected property name or }', 'Invalid property name. Property names must be enclosed in double quotes.'],
    ['Unexpected string in JSON at position 4', 'Invalid string format. Check for unescaped quotes or missing commas between properties.'],
    ['something else', 'something else'],
  ])('words %j as today’s English', (message, expected) => {
    expect(getJsonValidationError(err(message))).toBe(expected);
  });

  it('words the messages with the intl it is given', () => {
    const intl = createIntl({
      locale: 'fr-CA',
      defaultLocale: 'en',
      messages: { 'common.jsonError.invalidCharacter': "Caractère non valide ''{token}'' à la position {position}." },
    });
    expect(getJsonValidationError(err("Unexpected token '}' in JSON at position 12"), intl)).toBe(
      "Caractère non valide ''}'' à la position 12.",
    );
  });
});
