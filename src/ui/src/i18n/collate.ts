// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Ordering a table column by the text it shows, in the UI's language.
 *
 * A column whose cell translates a stored value (a status, a type, a role) is sorted by that
 * translation, not by the value: sorted by the value, French statuses come out in the order of
 * their English codes. And the comparison uses an `Intl.Collator` for the UI's locale, not
 * `String.prototype.localeCompare` with no locale, which collates for the browser's language
 * rather than the one the user chose (French (Canada) orders accents differently from
 * English, for one).
 */

/**
 * Two cell values compared the way Cloudscape's `useCollection` compares a `sortingField` with no
 * `sortingComparator`, except that strings are collated by `collator` (the UI's locale) rather
 * than by `localeCompare` with no locale. A missing value counts as `''`, and anything that is
 * not a pair of strings (numbers, booleans, a number against a string) keeps the hook's loose
 * `<` comparison, so numbers stay in numeric order. ISO timestamps are strings and keep their
 * chronological order under any collator, since they differ only in digits at fixed positions.
 */
export const compareValues = (collator: Intl.Collator, a: unknown, b: unknown): number => {
  const x = a ?? '';
  const y = b ?? '';
  if (typeof x === 'string' && typeof y === 'string') return collator.compare(x, y);
  // The same loose comparison the collection hook uses for mixed or non-string values.
  const p = x as number;
  const q = y as number;
  return p < q ? -1 : p == q ? 0 : 1;
};

/**
 * A `sortingComparator` ordering items by `value(item)` with {@link compareValues}, for a column
 * whose sort key is not a top-level field the collection hook could read by `sortingField`.
 */
export const compareByValue = <T>(value: (item: T) => unknown, locale: string): ((a: T, b: T) => number) => {
  const collator = new Intl.Collator(locale);
  return (a, b) => compareValues(collator, value(a), value(b));
};

/**
 * A `sortingComparator` ordering items by `shown(item)`, the text the column shows, collated
 * for `locale` (`intl.locale`). Ties fall back to `tieBreak` when given (the stored value, so
 * the order is stable when two values share a label).
 */
export const compareByShownText = <T>(
  shown: (item: T) => string,
  locale: string,
  tieBreak?: (item: T) => string,
): ((a: T, b: T) => number) => {
  const collator = new Intl.Collator(locale);
  return (a, b) => collator.compare(shown(a), shown(b)) || (tieBreak ? collator.compare(tieBreak(a), tieBreak(b)) : 0);
};
