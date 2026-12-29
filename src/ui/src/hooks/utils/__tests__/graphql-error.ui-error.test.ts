// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * `UiError`: an error the UI raises where `intl` does not reach. Its `message` is the English it
 * always had; the helpers that show an error word it in the UI's language when they are given `intl`.
 */

import { createIntl, defineMessages, type NoMessageValues } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { onIntlError } from '../../../i18n/LocaleProvider';
import { getErrorMessage } from '../../../utils/errorUtils';
import { describeApiError, extractGraphQLErrorMessage, raisedErrorMessages, UiError } from '../graphql-error';

const french = createIntl({
  locale: 'fr-CA',
  defaultLocale: 'en',
  onError: onIntlError,
  messages: {
    'common.apiError.noResult': "{operation} n'a renvoyé aucun résultat",
    'common.apiError.failed': 'Impossible de {action} : {error}',
  },
});
const english = createIntl({ locale: 'en', defaultLocale: 'en' });

const { action } = defineMessages<{ action: NoMessageValues }>({ action: { id: 'test.action', defaultMessage: 'load the history' } });

describe('UiError', () => {
  const err = new UiError(raisedErrorMessages.noResult, { operation: 'listDocumentHistory' });

  it('keeps the English it always had as its message, and is an Error', () => {
    expect(err).toBeInstanceOf(Error);
    expect(err.message).toBe('listDocumentHistory returned no result');
  });

  it('is worded in the language of the intl it is given', () => {
    expect(err.wordedWith(french)).toBe("listDocumentHistory n'a renvoyé aucun résultat");
    expect(err.wordedWith(english)).toBe('listDocumentHistory returned no result');
  });

  it('is worded by extractGraphQLErrorMessage and getErrorMessage only when they get intl', () => {
    expect(extractGraphQLErrorMessage(err)).toBe('listDocumentHistory returned no result');
    expect(extractGraphQLErrorMessage(err, french)).toBe("listDocumentHistory n'a renvoyé aucun résultat");
    expect(getErrorMessage(err)).toBe('listDocumentHistory returned no result');
    expect(getErrorMessage(err, french)).toBe("listDocumentHistory n'a renvoyé aucun résultat");
  });

  it('is the {error} of the failed-call sentence in the same language', () => {
    expect(describeApiError(err, action, french)).toBe("Impossible de load the history : listDocumentHistory n'a renvoyé aucun résultat");
    expect(describeApiError(err, 'load the history')).toBe('Failed to load the history: listDocumentHistory returned no result');
  });

  it('leaves any other error as it was', () => {
    const plain = new Error('Network down');
    expect(extractGraphQLErrorMessage(plain, french)).toBe('Network down');
    expect(getErrorMessage(plain, french)).toBe('Network down');
    expect(describeApiError({ errors: [{ message: 'BOOM' }] }, action, french)).toBe('Impossible de load the history : BOOM');
  });
});
