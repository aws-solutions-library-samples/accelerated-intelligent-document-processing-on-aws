// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The order of a Discovery panel's job list, by the column the user sorted. Shared by the
// single-document and multi-document panels, whose tables sort the same way.

import { compareByShownText } from '../../i18n/collate';

/** The fields that sort as times and as numbers; every other field sorts as text. */
const DATE_FIELDS = new Set(['createdAt', 'updatedAt']);

/**
 * `jobs` ordered by `field`: a date field by its time, a field in `numberFields` numerically
 * (a missing value as 0), and any other field as text collated for `locale` (`intl.locale`), not
 * the browser's language. A missing date or text sorts first ascending. A field named in
 * `shownText` (a status the column shows as a translated label) sorts by that text, not by the
 * stored value.
 */
export const sortJobs = <J extends object>(
  jobs: readonly J[],
  field: string,
  descending: boolean,
  locale: string,
  numberFields: readonly string[] = [],
  shownText: Readonly<Record<string, (job: J) => string>> = {},
): J[] => {
  const collator = new Intl.Collator(locale);
  const value = (job: J): unknown => (job as Record<string, unknown>)[field];
  const shown = Object.hasOwn(shownText, field) ? shownText[field] : undefined;
  const byShownText = shown && compareByShownText(shown, locale, (job: J) => String(value(job) ?? ''));
  const compare = (a: J, b: J): number => {
    if (byShownText) return byShownText(a, b);
    if (DATE_FIELDS.has(field)) {
      const time = (job: J) => (value(job) ? new Date(value(job) as string).getTime() : 0);
      return time(a) - time(b);
    }
    if (numberFields.includes(field)) return ((value(a) as number) ?? 0) - ((value(b) as number) ?? 0);
    return collator.compare((value(a) as string) || '', (value(b) as string) || '');
  };
  return [...jobs].sort((a, b) => (descending ? -compare(a, b) : compare(a, b)));
};
