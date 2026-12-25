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
