// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/** Text that more than one file of this page shows. */
import { defineMessages, type NoMessageValues } from './i18n.generated';

export const messages = defineMessages<{
  columnDocument: NoMessageValues;
  columnStatus: NoMessageValues;
  columnCounts: NoMessageValues;
  columnTotalRules: NoMessageValues;
  columnPolicyTypes: NoMessageValues;
  columnUpdated: NoMessageValues;
  countsValue: { readonly pass: string | number; readonly fail: string | number; readonly notFound: string | number };
  counter: { readonly total: string | number };
}>({
  columnDocument: {
    id: 'extensions.sampleHealthInsuranceReview.table.document',
    defaultMessage: 'Document',
    description: 'Column header of the table of claims, of the table of discovery jobs and of the list of visible columns in the preferences: the name of the document.',
  },
  columnStatus: {
    id: 'extensions.sampleHealthInsuranceReview.table.status',
    defaultMessage: 'Status',
    description: 'Column header of the table of claims, of the table of discovery jobs and of the list of visible columns in the preferences: the status of the claim or of the job.',
  },
  columnCounts: {
    id: 'extensions.sampleHealthInsuranceReview.table.counts',
    defaultMessage: 'Pass / Fail / Not found',
    description: 'Column header of the table of claims, label of a column in the list of visible columns in the preferences, and label on the claim page: the number of rules that passed, the number that failed and the number whose information was not found, shown as three numbers separated by slashes in that order.',
  },
  columnTotalRules: {
    id: 'extensions.sampleHealthInsuranceReview.table.totalRules',
    defaultMessage: 'Total rules',
    description: 'Column header of the table of claims, column in the preferences, and label on the claim page: the number of validation rules that were applied to the claim.',
  },
  columnPolicyTypes: {
    id: 'extensions.sampleHealthInsuranceReview.table.policyTypes',
    defaultMessage: 'Policy types',
    description: 'Column header of the table of claims, column in the preferences, and label on the claim page: the types of policy whose rules were applied to the claim.',
  },
  columnUpdated: {
    id: 'extensions.sampleHealthInsuranceReview.table.updated',
    defaultMessage: 'Updated',
    description: 'Column header of the table of claims, column in the preferences, label on the claim page and column header of the table of discovery jobs: the date and time of the last update.',
  },
  countsValue: {
    id: 'extensions.sampleHealthInsuranceReview.table.countsValue',
    defaultMessage: '{pass} / {fail} / {notFound}',
    description: 'Cell of the Pass / Fail / Not found column of the table of claims and value on the claim page: {pass} is the number of rules that passed, {fail} the number that failed and {notFound} the number whose information was not found, such as 12 / 1 / 0. Keep the order and the slashes.',
  },
  counter: {
    id: 'extensions.sampleHealthInsuranceReview.table.counter',
    defaultMessage: '({total})',
    description: 'Counter next to the title of a table or section: {total} is the number of items it holds, such as (40). Keep the parentheses.',
  },
});
