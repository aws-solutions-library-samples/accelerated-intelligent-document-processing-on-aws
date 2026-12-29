// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
/**
 * The CSV the Test Studio list of test runs downloads. Its column headers stay English on
 * purpose, in every language of the page, like the cells, which hold the stored values (run ids,
 * status codes, ISO dates): the file is read by other tools. Nothing here is a message.
 */

/** The columns of the downloaded CSV, in order. */
export const testRunsCsvHeader = [
  'Test Run ID',
  'Test Set',
  'Context',
  'Config Profile',
  'Status',
  'Files Count',
  'Created At',
  'Completed At',
];

/** The CSV text: the header row, then one row per run, every field quoted. */
export const testRunsCsv = (rows: (string | number)[][]): string =>
  [testRunsCsvHeader, ...rows].map((row) => row.map((field) => `"${field}"`).join(',')).join('\n');
