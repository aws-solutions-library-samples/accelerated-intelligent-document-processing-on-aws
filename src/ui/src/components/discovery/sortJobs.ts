// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The order of a Discovery panel's job list, by the column the user sorted. Shared by the
// single-document and multi-document panels, whose tables sort the same way.

/** The fields that sort as times and as numbers; every other field sorts as text. */
const DATE_FIELDS = new Set(['createdAt', 'updatedAt']);

/**
 * `jobs` ordered by `field`: a date field by its time, a field in `numberFields` numerically
 * (a missing value as 0), and any other field as text collated for `locale` (`intl.locale`), not
 * the browser's language. A missing date or text sorts first ascending.
 */
export const sortJobs = <J extends object>(
  jobs: readonly J[],
  field: string,
  descending: boolean,
  locale: string,
  numberFields: readonly string[] = [],
): J[] => {
  const collator = new Intl.Collator(locale);
  const value = (job: J): unknown => (job as Record<string, unknown>)[field];
  const compare = (a: J, b: J): number => {
    if (DATE_FIELDS.has(field)) {
      const time = (job: J) => (value(job) ? new Date(value(job) as string).getTime() : 0);
      return time(a) - time(b);
    }
    if (numberFields.includes(field)) return ((value(a) as number) ?? 0) - ((value(b) as number) ?? 0);
    return collator.compare((value(a) as string) || '', (value(b) as string) || '');
  };
  return [...jobs].sort((a, b) => (descending ? -compare(a, b) : compare(a, b)));
};
