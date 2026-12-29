// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The widths the Test Studio tables give a column so its header fits: a wrapping header's longest word, a
 * one-line header's whole text, a date column's dates as well, a column's cell texts on one line, and never below
 * Cloudscape's 120 px nor below the width a column already had; a text in wide characters at their full width;
 * and the key that makes a table mount again when one of them changes.
 */
import { describe, expect, it } from 'vitest';

import enCatalog from '../../../i18n/en.json';
import { formatDateTime } from '../../../i18n/format';
import frCACatalog from '../../../i18n/fr-CA.json';
import { columnWidthsKey, dateTimeColumnWidth, headerMinWidth, headerWidth, LONGEST_DATE_TIME, textColumnWidth } from '../headerWidths';

describe('headerMinWidth', () => {
  it("fits a wrapping header's longest word", () => {
    // « Identifiant du jeu de tests »: « Identifiant » is the longest word, 11 characters.
    expect(headerMinWidth('Identifiant du jeu de tests')).toBe(11 * 8 + 72);
    expect(headerMinWidth('Type de classification')).toBe(14 * 8 + 72);
  });

  it("keeps Cloudscape's 120 px for a short header", () => {
    expect(headerMinWidth('Source')).toBe(120);
    expect(headerMinWidth('')).toBe(120);
  });
});

describe('headerWidth', () => {
  it('fits a one-line header, and keeps a wider width', () => {
    expect(headerWidth('Nombre de fichiers', 100)).toBe(18 * 8 + 72);
    expect(headerWidth('Statut', 200)).toBe(200);
  });
});

describe('a text in wide characters', () => {
  // A header of 7 wide characters (Hangul syllables) and 3 narrow signs. Chromium draws it 105.44 px wide at the
  // header's 14 px bold, with Open Sans and a CJK fallback font for the syllables, where 8 px a character counts 80.
  const WIDE_HEADER = '페이지(예상/예측)';

  it('gets at least the width its text needs, a wide character counted at the full 14 px', () => {
    expect(headerWidth(WIDE_HEADER, 120)).toBeGreaterThanOrEqual(Math.ceil(105.44) + 72);
    expect(headerWidth(WIDE_HEADER, 120)).toBe(7 * 14 + 3 * 8 + 72);
    // A Hangul syllable, a Han ideograph, hiragana, katakana, a full-width letter and sign, and CJK punctuation.
    for (const wide of ['페', '頁', 'ぺ', 'ペ', 'Ａ', '（', '、']) {
      expect(headerWidth(wide, 0), wide).toBe(14 + 72);
    }
    // A wrapping header's longest word, a cell's text and a date are measured the same way.
    expect(headerMinWidth(`${WIDE_HEADER} 페이지`)).toBe(7 * 14 + 3 * 8 + 72);
    expect(textColumnWidth(undefined, [WIDE_HEADER], 100)).toBe(7 * 14 + 3 * 8 + 40);
    expect(dateTimeColumnWidth('Date', () => '2026年12月28日', 120)).toBe(8 * 8 + 3 * 14 + 72);
  });

  it('measures every English and French catalog text at 8 px a character', () => {
    const texts = [
      ...Object.values(enCatalog as Record<string, { defaultMessage: string }>).map((entry) => entry.defaultMessage),
      ...Object.values(frCACatalog as Record<string, { message: string }>).map((entry) => entry.message),
    ];
    const longestWord = (text: string): number => Math.max(0, ...text.split(/\s+/).map((word) => word.length));
    const changed = texts.filter(
      (text) =>
        headerWidth(text, 0) !== text.length * 8 + 72 ||
        headerMinWidth(text) !== Math.max(120, longestWord(text) * 8 + 72) ||
        textColumnWidth(undefined, [text], 0) !== text.length * 8 + 40,
    );
    expect(texts.length).toBeGreaterThan(10_000);
    expect(changed).toEqual([]);
  });
});

describe('dateTimeColumnWidth', () => {
  it('fits the longest date and time as the language writes it, and the header', () => {
    const french = (date: Date): string => formatDateTime(date, 'fr-CA');
    // « 2026-12-28 22 h 58 min 58 s »: 27 characters, wider than « Date de création ». (ICU releases differ on
    // which space they put between the fields, so any space is read as one.)
    expect(french(LONGEST_DATE_TIME).replace(/\s/g, ' ')).toBe('2026-12-28 22 h 58 min 58 s');
    expect(dateTimeColumnWidth('Date de création', french, 120)).toBe(27 * 8 + 72);
    // A header wider than its dates wins, as does a wider width.
    expect(dateTimeColumnWidth('A header wider than any date or time', () => '1/1/26', 120)).toBe(36 * 8 + 72);
    expect(dateTimeColumnWidth('Created', () => '1/1/26', 400)).toBe(400);
  });

  it('takes the longest form of every field: two-digit month, day, hour, minute and second', () => {
    const en = LONGEST_DATE_TIME.toLocaleString('en-US');
    expect(en).toMatch(/^12\/28\/2026, 10:58:58\sPM$/);
  });
});

describe('textColumnWidth', () => {
  it("fits the longest cell's text on one line, and the header, and never less than the width", () => {
    // « Classification selon les règles de politique »: 44 characters, wider than « Contexte » and than 180 px.
    expect(textColumnWidth('Contexte', ['OCR', 'Classification selon les règles de politique'], 180)).toBe(44 * 8 + 40);
    expect(textColumnWidth('A header wider than its cells', ['OCR'], 120)).toBe(29 * 8 + 72);
    expect(textColumnWidth('Context', ['Classification', 'OCR'], 180)).toBe(180);
    // A header that is data, such as a run's ID, is not measured.
    expect(textColumnWidth(undefined, ['1 234,5678 US$'], 100)).toBe(14 * 8 + 40);
    expect(textColumnWidth(undefined, ['S. O.'], 100)).toBe(100);
    expect(textColumnWidth(undefined, [], 100)).toBe(100);
  });
});

describe('columnWidthsKey', () => {
  it('changes when a width or a minimum width changes, and only then', () => {
    const columns = [
      { id: 'name', width: 160, header: 'Nom' },
      { id: 'files', minWidth: 152, header: 'Fichiers' },
    ];
    const key = columnWidthsKey(columns);
    expect(columnWidthsKey(columns.map((column) => ({ ...column, header: 'Name' })))).toBe(key);
    expect(columnWidthsKey([{ ...columns[0], width: 224 }, columns[1]])).not.toBe(key);
    expect(columnWidthsKey([columns[0], { ...columns[1], minWidth: 120 }])).not.toBe(key);
  });
});
