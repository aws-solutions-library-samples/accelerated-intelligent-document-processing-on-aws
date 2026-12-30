// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Edit Page Grouping board's screen-reader sentences in French (Canada), as the catalog writes
 * them, with 0, 1 and 2 other selected pages moving with the dragged one: none says nothing more
 * (the board trims the space the empty branch leaves), and 1 and 2 agree. The no-break spaces
 * the catalog puts before French punctuation are read as spaces.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/en.json';
import fr from '../../../i18n/fr-CA.json';

const english = en as Record<string, { defaultMessage: string }>;
const french = fr as Record<string, { message: string }>;

const inFrench = (id: string, values: Record<string, string | number>): string => {
  const intl = createIntl({
    locale: 'fr-CA',
    messages: { [id]: french[id].message },
    onError: (error) => {
      throw error;
    },
  });
  return intl
    .formatMessage({ id, defaultMessage: english[id].defaultMessage }, values)
    .replace(/[\u00a0\u202f]/g, ' ')
    .trim();
};

const PLACES = { id: '3', before: '5', section: '2' };
const ONE = '1 autre page sélectionnée';
const TWO = '2 autres pages sélectionnées';

describe('the page board’s drag sentences in French (Canada)', () => {
  it.each([
    ['common.pageGrouping.dragStart', 'Page 3 saisie.', 'se déplace avec elle.', 'se déplacent avec elle.'],
    [
      'common.pageGrouping.dragOverBefore',
      'La page 3 est au-dessus de la page 5 dans la section 2. La déposer ici la place avant la page 5.',
      'se déplace avec elle.',
      'se déplacent avec elle.',
    ],
    [
      'common.pageGrouping.dragOverInOrder',
      'La page 3 est au-dessus de la section 2. La déposer ici la place dans cette section, dans l’ordre du document.',
      'se déplace avec elle.',
      'se déplacent avec elle.',
    ],
    [
      'common.pageGrouping.dragEndBefore',
      'Page 3 déposée avant la page 5 dans la section 2.',
      'a été déplacée avec elle.',
      'ont été déplacées avec elle.',
    ],
    [
      'common.pageGrouping.dragEndInOrder',
      'Page 3 déposée dans la section 2, dans l’ordre du document.',
      'a été déplacée avec elle.',
      'ont été déplacées avec elle.',
    ],
  ])('%s', (id, sentence, oneVerb, twoVerb) => {
    expect([0, 1, 2].map((others) => inFrench(id, { ...PLACES, others }))).toEqual([
      sentence,
      `${sentence} ${ONE} ${oneVerb}`,
      `${sentence} ${TWO} ${twoVerb}`,
    ]);
  });
});
