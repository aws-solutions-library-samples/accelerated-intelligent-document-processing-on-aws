// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Column widths that fit a table's header in the language it is shown in. Cloudscape sizes a column from its
 * `width` and `minWidth`, never from its header, so a header longer than its column is cut to « No… » (with
 * `wrapLines` off) or broken inside a word, « Identifia / nt » (with it on). French headers are the longest the
 * Test Studio tables show, and the widths follow whichever language is shown.
 *
 * shortcut: the text's width is estimated from its length at Cloudscape's 14 px bold header font (about 7 px a
 * character, counted as 8 for margin) plus the cell's padding, sort icon and resize handle; measure the rendered
 * text instead if a header still does not fit.
 */

/** Width of one character of a header, counted generously. */
const CHARACTER_PX = 8;
/** A header cell's padding, its sort icon and its resize handle. */
const HEADER_CELL_PX = 72;
/** Cloudscape's own default and smallest column width. */
const DEFAULT_COLUMN_PX = 120;

/** The narrowest width at which a header that wraps (`wrapLines`) breaks only between words. */
export const headerMinWidth = (header: string): number => {
  const longestWord = Math.max(0, ...header.split(/\s+/).map((word) => word.length));
  return Math.max(DEFAULT_COLUMN_PX, longestWord * CHARACTER_PX + HEADER_CELL_PX);
};

/** A width that shows a header that does not wrap on one line, and never less than `width`. */
export const headerWidth = (header: string, width: number): number => Math.max(width, header.length * CHARACTER_PX + HEADER_CELL_PX);
