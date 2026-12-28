// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The widths the Test Studio tables give a column so its header fits: a wrapping header's longest word, a
 * one-line header's whole text, and never below Cloudscape's 120 px nor below the width a column already had.
 */
import { describe, expect, it } from 'vitest';

import { headerMinWidth, headerWidth } from '../headerWidths';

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
