// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The JSON parse error texts: without an `intl` they are the English, apostrophes included;
 * with one they come from its catalog. A token shows between one pair of quotes in each
 * language, whether or not the parser's own text quotes it (Bob Strahan's note on #3222).
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import frCA from '../../../i18n/fr-CA.json';
import { getJsonValidationError } from '../utilities';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

const err = (message: string) => ({ message, toString: () => message });

describe('getJsonValidationError', () => {
  it.each([
    // A parser that quotes the token itself, and one that does not: one pair of quotes either way.
    [
      "Unexpected token '}' in JSON at position 12",
      "Invalid character '}' found at position 12. Check for missing quotes, commas, or brackets.",
    ],
    [
      'Unexpected token } in JSON at position 12',
      "Invalid character '}' found at position 12. Check for missing quotes, commas, or brackets.",
    ],
    [
      'Unexpected token "x" in JSON at position 3',
      "Invalid character 'x' found at position 3. Check for missing quotes, commas, or brackets.",
    ],
    // A lone quote is the token, not a pair.
    [
      "Unexpected token ' in JSON at position 0",
      "Invalid character ''' found at position 0. Check for missing quotes, commas, or brackets.",
    ],
    ['Unexpected token }', 'Invalid JSON syntax. Check for missing quotes, commas, or brackets.'],
    ['Unexpected end of JSON input', 'Incomplete JSON file. The file appears to be cut off or missing closing brackets.'],
    ['Expected property name or }', 'Invalid property name. Property names must be enclosed in double quotes.'],
    ['Unexpected string in JSON at position 4', 'Invalid string format. Check for unescaped quotes or missing commas between properties.'],
    ['something else', 'something else'],
  ])('words %j in English', (message, expected) => {
    expect(getJsonValidationError(err(message))).toBe(expected);
  });

  it('words the messages with the intl it is given', () => {
    const intl = createIntl({
      locale: 'fr-CA',
      defaultLocale: 'en',
      messages: { 'common.jsonError.invalidCharacter': "Caractère non valide ''{token}'' à la position {position}." },
    });
    expect(getJsonValidationError(err("Unexpected token '}' in JSON at position 12"), intl)).toBe(
      "Caractère non valide '}' à la position 12.",
    );
  });

  it('shows the token between one pair of guillemets in French (Canada), quoted by the parser or not', () => {
    const intl = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: FR });
    const expected = FR['common.jsonError.invalidCharacter'].replace('{token}', '}').replace('{position}', '12');
    expect(expected).toMatch(/«\s\}\s»/);
    expect(getJsonValidationError(err("Unexpected token '}' in JSON at position 12"), intl)).toBe(expected);
    expect(getJsonValidationError(err('Unexpected token } in JSON at position 12'), intl)).toBe(expected);
  });
});
