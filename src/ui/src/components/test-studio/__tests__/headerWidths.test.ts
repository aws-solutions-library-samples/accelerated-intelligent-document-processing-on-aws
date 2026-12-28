// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The widths the Test Studio tables give a column so its header fits: a wrapping header's longest word, a
 * one-line header's whole text, a date column's dates as well, and never below Cloudscape's 120 px nor below the
 * width a column already had; and the key that makes a table mount again when one of them changes.
 */
import { describe, expect, it } from 'vitest';

import { formatDateTime } from '../../../i18n/format';
import { columnWidthsKey, dateTimeColumnWidth, headerMinWidth, headerWidth, LONGEST_DATE_TIME } from '../headerWidths';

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
