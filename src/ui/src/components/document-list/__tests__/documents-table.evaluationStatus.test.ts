// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Documents table's Evaluation column shows the label of the stored evaluation status, and
 * sorts by it. English shows the stored value; a fixture fr-CA catalog spells it out; a value
 * the map does not know is shown as stored in every language.
 */

import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { onIntlError } from '../../../i18n/LocaleProvider';
import { evaluationStatusLabel } from '../../common/evaluation-status-label';
import { COLUMN_DEFINITIONS_MAIN, type MappedDocument } from '../documents-table-config';

const STATUSES = [
  ['COMPLETED', 'completed', 'Terminée'],
  ['NO_BASELINE', 'noBaseline', 'Aucune référence'],
  ['DISABLED', 'disabled', 'Désactivée'],
  ['BASELINE_AVAILABLE', 'baselineAvailable', 'Référence disponible'],
  ['BASELINE_COPYING', 'baselineCopying', 'Copie de la référence en cours'],
  ['BASELINE_ERROR', 'baselineError', 'Échec de la copie de la référence'],
  ['FAILED', 'failed', 'Échec'],
  ['TIMED_OUT', 'timedOut', 'Délai dépassé'],
  ['RUNNING', 'running', 'En cours'],
] as const;

const FR = {
  'documents.table.notApplicable': 'S. O.',
  ...Object.fromEntries(STATUSES.map(([, id, label]) => [`documents.evaluationStatus.${id}`, label])),
};
const english = createIntl({ locale: 'en', defaultLocale: 'en', onError: onIntlError });
const french = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: FR, onError: onIntlError });

const doc = (objectKey: string, evaluationStatus?: string): MappedDocument => ({ objectKey, evaluationStatus }) as MappedDocument;
const column = (intl?: ReturnType<typeof createIntl>) => {
  const found = COLUMN_DEFINITIONS_MAIN([], 'PRODUCTION', false, intl).find((c) => c.id === 'evaluationStatus');
  if (!found?.sortingComparator) throw new Error('no sortable evaluationStatus column');
  return found;
};

describe('evaluationStatusLabel', () => {
  it.each(STATUSES)('shows %s as stored under en and spelled out under fr-CA', (status, _id, label) => {
    expect(evaluationStatusLabel(status, english)).toBe(status);
    expect(evaluationStatusLabel(status, french)).toBe(label);
  });

  it('shows a value it does not know as stored, in every language', () => {
    expect(evaluationStatusLabel('SOMETHING_NEW', french)).toBe('SOMETHING_NEW');
    expect(evaluationStatusLabel('SOMETHING_NEW', english)).toBe('SOMETHING_NEW');
    expect(evaluationStatusLabel('constructor', french)).toBe('constructor');
  });
});

describe('the Evaluation column', () => {
  it('shows the stored value without intl and under en', () => {
    expect(column().cell(doc('a', 'COMPLETED'))).toBe('COMPLETED');
    expect(column(english).cell(doc('a', 'BASELINE_ERROR'))).toBe('BASELINE_ERROR');
    expect(column(english).cell(doc('a'))).toBe('N/A');
  });

  it('shows the label under fr-CA, an unknown value as stored, and the placeholder for none', () => {
    expect(column(french).cell(doc('a', 'COMPLETED'))).toBe('Terminée');
    expect(column(french).cell(doc('a', 'SOMETHING_NEW'))).toBe('SOMETHING_NEW');
    expect(column(french).cell(doc('a'))).toBe('S. O.');
  });

  it('sorts by the label shown under fr-CA, not by the stored value', () => {
    const docs = [doc('done', 'COMPLETED'), doc('failed', 'FAILED'), doc('none', 'NO_BASELINE'), doc('blank')];
    // Stored order would be COMPLETED, FAILED, NO_BASELINE; shown: Aucune référence, Échec, Terminée.
    expect([...docs].sort(column(french).sortingComparator!).map((d) => d.objectKey)).toEqual(['blank', 'none', 'failed', 'done']);
    expect([...docs].sort(column(english).sortingComparator!).map((d) => d.objectKey)).toEqual(['blank', 'done', 'failed', 'none']);
  });
});
