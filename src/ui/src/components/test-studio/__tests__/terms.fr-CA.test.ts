// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The French words Test Studio's screens share, read from the real catalog: one English term reads with one
 * French word on the same screens, as the rest of the catalog words it, the sentences that misread are fixed
 * (review-pr2.md B2 and B3), the wizard's example name is French and still a valid name (A5), and the label-quality
 * tiers and the other product terms this PR first puts in French read as the glossary names them (review-pr2-r2.md R4
 * and its twins).
 */
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { describe, expect, it } from 'vitest';

import en from '../../../i18n/en.json';
import frCA from '../../../i18n/fr-CA.json';
import { validateTestSetName } from '../testSetOptions';

const FR: Record<string, string> = Object.fromEntries(
  Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]),
);
const EN: Record<string, string> = Object.fromEntries(
  Object.entries(en as Record<string, { defaultMessage: string }>).map(([id, entry]) => [id, entry.defaultMessage]),
);
const T = 'testStudio';

/** The glossary's term and French; the rows this test reads hold no comma in either, so the line's first two fields. */
const GLOSSARY = new Map(
  readFileSync(join(__dirname, '../../../i18n/glossary.fr-CA.csv'), 'utf-8')
    .split('\n')
    .map((line) => line.split(',') as [string, string]),
);

describe("Test Studio's French terms", () => {
  it('says « Non étiqueté » for an unlabeled set, as the Test Sets table does', () => {
    const unlabeled = FR[`${T}.testSets.labelUnlabeled`];
    expect(unlabeled).toBe('Non étiqueté');
    expect(FR[`${T}.testSetDetail.unlabeledBadge`]).toBe(unlabeled);
    expect(FR[`${T}.testSetDetail.reviewStateUnlabeled`]).toBe(unlabeled);
    expect(FR[`${T}.testSetDetail.resetBody`]).toContain(`<b>${unlabeled}</b>`);
  });

  it('words "Modified after" as the Add documents dialog does', () => {
    const dialog = FR[`${T}.addDocuments.modifiedAfterLabel`];
    expect(FR[`${T}.createTestSetWizard.modifiedAfterLabel`].startsWith(dialog)).toBe(true);
  });

  it('heads the Created column and names packet splitting as the rest of the catalog does', () => {
    expect(FR[`${T}.testSets.columnCreated`]).toBe('Créé');
    expect(FR[`${T}.testSetOptions.classTypePacketSplitting`]).toBe('Fractionnement de paquets');
  });

  it('asks for the confirmation with « saisissez », as the other type-to-confirm label', () => {
    expect(FR['featurePage.terraform.confirmTypeLabel']).toContain('saisissez');
    expect(FR[`${T}.testSetDetail.resetConfirmLabel`]).toMatch(/^Pour confirmer, saisissez /);
  });

  it('says « évaluer » for scoring a set or a configuration, never « noter »', () => {
    for (const key of ['partialBody', 'priorBody', 'undiscriminatingBody', 'undiscriminatingBodyAuroc']) {
      expect(FR[`${T}.reviewEffort.${key}`], key).not.toMatch(/\bnot(é|ez|ation)/);
    }
    expect(FR[`${T}.reviewEffort.partialBody`]).toContain('révisés ou évalués');
    expect(FR[`${T}.reviewEffort.undiscriminatingBody`]).toMatch(/réévaluez\.$/);
  });

  it("gives the wizard's example name in French, keeping the name rules", () => {
    const example = FR[`${T}.createTestSetWizard.namePlaceholder`];
    expect(example).toBeDefined();
    expect(example).not.toBe('my-invoices-benchmark');
    expect(validateTestSetName(example)).toBe(true);
  });

  it('fixes the sentences that misread', () => {
    expect(FR[`${T}.reviewEffort.nothingBody`]).toContain('par rapport à ce jeu');
    expect(FR[`${T}.reviewEffort.showMath`]).toMatch(/exactitude des étiquettes donnée$/);
    expect(FR[`${T}.generateSyntheticForm.nameRules`]).toMatch(/^Lettres non accentuées, /);
    expect(FR[`${T}.annotationEditFlags.groundTruthReadOnly`]).toMatch(/^Seuls la personne .* peuvent le modifier/);
    expect(FR[`${T}.testSets.pageDescription`]).toMatch(/^Gérez /);
    expect(FR[`${T}.createTestSetWizard.notChecked`]).toBe('non vérifiés');
  });

  it('names the label-quality tiers as the glossary does', () => {
    for (const [tier, term] of [
      ['tierGold', 'Gold'],
      ['tierSilver', 'Silver'],
      ['tierBronze', 'Bronze'],
      ['tierUnrated', 'Unrated'],
    ]) {
      expect(GLOSSARY.get(term), `the glossary row for ${term}`).toBeDefined();
      expect(FR[`${T}.testSetDetail.${tier}`]).toBe(GLOSSARY.get(term));
    }
  });

  it('words the other product terms it first puts in French as the glossary does, in every entry that names them', () => {
    for (const term of ['active reference', 'estimated label accuracy', 'review effort', 'team annotation']) {
      const french = GLOSSARY.get(term);
      expect(french, `the glossary row for ${term}`).toBeDefined();
      const ids = Object.keys(EN).filter((id) => EN[id].toLowerCase().includes(term));
      expect(ids.length, `entries that name ${term}`).toBeGreaterThan(0);
      for (const id of ids) {
        expect(FR[id].toLowerCase(), id).toContain(french!.toLowerCase());
      }
    }
  });
});
