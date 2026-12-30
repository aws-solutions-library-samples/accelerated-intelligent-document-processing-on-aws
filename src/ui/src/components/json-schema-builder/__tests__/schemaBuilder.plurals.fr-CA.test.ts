// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The schema editors' counted messages in French (Canada), as the catalog writes them, at 0, 1
 * and 2, in each branch of their kind (policy rules or document attributes): French puts 0 and 1
 * in the `one` form. Wipe All's dialog opens only with at least one class (its button is
 * disabled at none), and says "the only class" at one. Tags are written out as <strong>; the
 * no-break spaces the catalog puts before French punctuation are read as spaces.
 */
import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';
import en from '../../../i18n/en.json';
import fr from '../../../i18n/fr-CA.json';

const english = en as Record<string, { defaultMessage: string }>;
const french = fr as Record<string, { message: string }>;

const strong = (chunks: string[]): string => `<strong>${chunks.join('')}</strong>`;

const inFrench = (id: string, values: Record<string, unknown>): string => {
  const intl = createIntl({
    locale: 'fr-CA',
    messages: { [id]: french[id].message },
    onError: (error) => {
      throw error;
    },
  });
  const out = intl.formatMessage({ id, defaultMessage: english[id].defaultMessage }, values as Record<string, string>);
  return (Array.isArray(out) ? out.join('') : String(out)).replace(/[\u00a0\u202f]/g, ' ');
};

describe('the schema editors’ counted messages in French (Canada)', () => {
  it.each([
    [
      'schemaBuilder.builder.classesHeader',
      { kind: 'policy' },
      [
        'Classes de politique (0 type de politique)',
        'Classes de politique (1 type de politique)',
        'Classes de politique (2 types de politique)',
      ],
    ],
    [
      'schemaBuilder.builder.classesHeader',
      { kind: 'other' },
      ['Classes (0 type de document)', 'Classes (1 type de document)', 'Classes (2 types de document)'],
    ],
    ['schemaBuilder.builder.typeClassCount', { kind: 'policy' }, ['0 règle', '1 règle', '2 règles']],
    ['schemaBuilder.builder.typeClassCount', { kind: 'other' }, ['0 attribut', '1 attribut', '2 attributs']],
    ['schemaBuilder.builder.sharedClassCount', {}, ['0 attribut', '1 attribut', '2 attributs']],
    ['schemaBuilder.standardClasses.attributeCount', {}, ['0 attribut', '1 attribut', '2 attributs']],
    [
      'schemaBuilder.builder.deleteAttributes',
      {},
      [
        'Cette classe compte 0 attribut qui sera également supprimé.',
        'Cette classe compte 1 attribut qui sera également supprimé.',
        'Cette classe compte 2 attributs qui seront également supprimés.',
      ],
    ],
    ['schemaBuilder.canvas.schemaCount', {}, ['0 schéma', '1 schéma', '2 schémas']],
    [
      'schemaBuilder.inspector.usedInHelp',
      {},
      [
        'Cette classe est référencée par 0 attribut',
        'Cette classe est référencée par 1 attribut',
        'Cette classe est référencée par 2 attributs',
      ],
    ],
    [
      'schemaBuilder.preview.includesDefs',
      {},
      [
        'Ce schéma comprend 0 classe référencée dans $defs',
        'Ce schéma comprend 1 classe référencée dans $defs',
        'Ce schéma comprend 2 classes référencées dans $defs',
      ],
    ],
  ])('%s %j', (id, values, expected) => {
    expect([0, 1, 2].map((count) => inFrench(id, { ...values, count }))).toEqual(expected);
  });

  it.each([
    ['policy', 'la seule classe de politique', 'les 2 classes de politique'],
    ['other', 'la seule classe de document', 'les 2 classes de document'],
  ])('asks before Wipe All, for one class and for two (%s)', (kind, one, two) => {
    const say = (count: number) => inFrench('schemaBuilder.builder.wipeConfirm', { kind, count, strong });
    expect(say(1)).toBe(`Voulez-vous vraiment supprimer <strong>${one}</strong>? Cette action est irréversible.`);
    expect(say(2)).toBe(`Voulez-vous vraiment supprimer <strong>${two}</strong>? Cette action est irréversible.`);
  });
});
