// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Column widths that fit a table's header in the language it is shown in. Cloudscape sizes a column from its
 * `width` and `minWidth`, never from its header, so a header longer than its column is cut to « No… » (with
 * `wrapLines` off) or broken inside a word, « Identifia / nt » (with it on). A header can be longer in one
 * language than in another, in characters or in the width of each character. A cell's text is cut the same way
 * in a table that does not wrap, such as a French metric name in the accuracy table of the page comparing test
 * runs. A resizable `Table` reads its columns' widths once, when it mounts, so a table that takes these widths is
 * keyed by `columnWidthsKey`: it mounts again when one of them changes, after a language switch too, and the
 * widths follow whichever language is shown.
 *
 * shortcut: the text's width is estimated from its characters at Cloudscape's 14 px bold header font (about 7 px
 * a Latin character, counted as 8 for margin; a wide character, such as a Hangul syllable or a Han ideograph, at
 * the font's full 14 px) plus the cell's padding, sort icon and resize handle; measure the rendered text instead
 * if a header still does not fit.
 */

/** Width of one character of a header, counted generously. */
const CHARACTER_PX = 8;
/** Width of one wide character of a header: the font's full size. */
const WIDE_CHARACTER_PX = 14;
/** The wide characters: Hangul, Han ideographs, hiragana, katakana, CJK punctuation and the full-width forms. */
const WIDE_CHARACTERS = /[\p{Script=Hangul}\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\u3000-\u303f\uff01-\uff60\uffe0-\uffe6]/gu;

/** The estimated width of `text` on one line: a wide character at `WIDE_CHARACTER_PX`, every other UTF-16 unit at `CHARACTER_PX`. */
const textPx = (text: string): number => {
  const wide = text.match(WIDE_CHARACTERS) ?? [];
  return (text.length - wide.join('').length) * CHARACTER_PX + wide.length * WIDE_CHARACTER_PX;
};

/** A header cell's padding, its sort icon and its resize handle. */
const HEADER_CELL_PX = 72;
/** Cloudscape's own default and smallest column width. */
const DEFAULT_COLUMN_PX = 120;

/** The narrowest width at which a header that wraps (`wrapLines`) breaks only between words. */
export const headerMinWidth = (header: string): number => {
  const longestWordPx = Math.max(0, ...header.split(/\s+/).map(textPx));
  return Math.max(DEFAULT_COLUMN_PX, longestWordPx + HEADER_CELL_PX);
};

/** A width that shows a header that does not wrap on one line, and never less than `width`. */
export const headerWidth = (header: string, width: number): number => Math.max(width, textPx(header) + HEADER_CELL_PX);

/** A body cell's padding, on both sides. */
const BODY_CELL_PX = 40;

/**
 * A width that shows, on one line, a column's header and each of its cells' texts as the UI writes them in its
 * language (a metric name, an amount), and never less than `width`: for a table whose lines do not wrap. A
 * cell's text is estimated as a header's is, which is generous for a cell's lighter font, plus the cell's padding.
 * `header` is `undefined` when the header is data that reads the same in every language, such as a run's ID.
 */
export const textColumnWidth = (header: string | undefined, texts: Iterable<string>, width: number): number =>
  Math.max(header === undefined ? width : headerWidth(header, width), ...Array.from(texts, (text) => textPx(text) + BODY_CELL_PX));

/**
 * An instant whose date and time are at their longest in a numeric format: two-digit month, day, minute and
 * second, and a two-digit hour on a 12-hour clock as on a 24-hour one (10 PM, 22 h).
 */
export const LONGEST_DATE_TIME = new Date(2026, 11, 28, 22, 58, 58);

/**
 * A width that shows, on one line, a date and time column's header and its dates as `formatDateTime` writes them
 * (the UI's language), and never less than `width`. A date's text is estimated as a header's is, which is
 * generous for a cell's lighter font.
 */
export const dateTimeColumnWidth = (header: string, formatDateTime: (date: Date) => string, width: number): number =>
  Math.max(headerWidth(header, width), headerWidth(formatDateTime(LONGEST_DATE_TIME), width));

/** The widths a resizable `Table` reads when it mounts. */
interface ColumnWidths {
  readonly id?: string;
  readonly width?: number | string;
  readonly minWidth?: number | string;
}

/**
 * A `key` for a resizable Cloudscape `Table` that changes when one of its columns' `width` or `minWidth` does.
 * The table reads those once, when it mounts, and keeps them in its own state, so after a language switch (or a
 * catalog that arrives after its first render) it would keep the widths of the language it mounted in; keyed by
 * this, it mounts again and takes the new ones. A width the user dragged takes its computed value again then;
 * selection, sorting and filtering are the page's and stay.
 */
export const columnWidthsKey = (columns: ReadonlyArray<ColumnWidths>): string =>
  columns.map(({ id, width, minWidth }) => `${id ?? ''}:${width ?? ''}:${minWidth ?? ''}`).join(',');
