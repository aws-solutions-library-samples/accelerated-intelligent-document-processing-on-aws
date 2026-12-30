// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The CSV the configuration comparison offers for download. English by design, like every export:
 * the column header and the text of an empty cell stay the same in every language of the screen
 * (src/i18n/README.md, "Paying a file down").
 */

/** One configuration path whose value differs between the versions compared. */
export interface ComparedDifference {
  field: string;
  values: Record<string, string>;
}

/** The CSV text: a header row (Field, then one column per version) and one row per difference. */
export function differencesToCsv(versions: string[], differences: ComparedDifference[]): string {
  const headers = ['Field', ...versions];
  const rows = differences.map((diff) => [diff.field, ...versions.map((version) => diff.values[version] || 'Not set')]);
  return [headers, ...rows].map((row) => row.map((cell) => `"${cell}"`).join(',')).join('\n');
}
