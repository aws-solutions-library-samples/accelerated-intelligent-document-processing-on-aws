// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A successful abort that could not confirm every document stopped is shown as
 * such (#1609): the run is ABORTED, but the documents the response names may still
 * be processing, and a plain "Successfully aborted" banner would hide that.
 *
 * Both lines are in the UI's language (#3061): under French (Canada) the success
 * line and the warning's lead are French, and only the per-run detail the server
 * sends stays as it was sent.
 */
import { readFileSync } from 'fs';
import { resolve } from 'path';
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import { abortSuccessMessages } from '../abortResultMessages';

const english = createIntl({ locale: 'en', defaultLocale: 'en' });
const french = createIntl({
  locale: 'fr-CA',
  defaultLocale: 'en',
  messages: Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message])),
});

const DETAIL = 'run-1: 3 of 3 document(s) were not confirmed stopped and may still be processing: refused';
const INCOMPLETE = {
  success: true,
  message: 'Aborted 1 test run(s); 3 document(s) not confirmed stopped',
  abortedCount: 1,
  failedCount: 0,
  errors: [DETAIL],
};

describe('abortSuccessMessages', () => {
  it('reports a clean abort with no warning', () => {
    expect(
      abortSuccessMessages({ success: true, message: 'Aborted 1 test run(s)', abortedCount: 1, failedCount: 0, errors: null }, english),
    ).toEqual({
      success: 'Successfully aborted 1 test run',
      warning: null,
    });
  });

  it('counts the runs, and the ones that failed', () => {
    expect(abortSuccessMessages({ success: true, abortedCount: 2, failedCount: 1 }, english).success).toBe(
      'Successfully aborted 2 test runs, 1 failed',
    );
  });

  it('warns, with the reasons, when documents were not confirmed stopped', () => {
    const { success, warning } = abortSuccessMessages(INCOMPLETE, english);
    expect(success).toBe('Successfully aborted 1 test run');
    expect(warning).toContain('could not confirm that every document stopped');
    expect(warning).toContain(DETAIL);
  });

  it('speaks French (Canada), keeping the server detail as sent', () => {
    expect(abortSuccessMessages({ success: true, abortedCount: 2, failedCount: 1 }, french).success).toBe(
      '2 exécutions de test interrompues, 1 en échec',
    );
    const { success, warning } = abortSuccessMessages(INCOMPLETE, french);
    expect(success).toBe('1 exécution de test interrompue');
    expect(warning).toMatch(/^L’interruption n’a pas pu confirmer que tous les documents se sont arrêtés/);
    expect(warning).toContain(DETAIL);
    expect(warning).not.toContain('Aborted 1 test run(s)');
  });

  it('words a coded server detail in French (Canada) and shows it as sent in English', () => {
    const coded = { ...INCOMPLETE, errors: ['INVALID_STATE: run-2 is not running'] };
    expect(abortSuccessMessages(coded, english).warning).toContain('INVALID_STATE: run-2 is not running');
    const { warning } = abortSuccessMessages(coded, french);
    expect(warning).toContain('État non valide\u00a0: run-2 is not running');
    expect(warning).not.toContain('INVALID_STATE');
  });

  it('is what the Test Studio list shows after an abort', () => {
    const source = readFileSync(resolve(__dirname, '../TestResultsList.tsx'), 'utf8');
    const handler = source.slice(source.indexOf('const confirmAbort'), source.indexOf('return abortResult;'));
    expect(handler).toContain('abortSuccessMessages(abortResult, intl)');
    expect(handler).toContain('setErrorMessage(warning)');
  });
});
