// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The results table's Outcome column sorts by the outcome shown, in the UI's language: in
 * French (Canada), with the real catalog, "Détenu par un autre réviseur" (HELD_BY_OTHER)
 * comes before "Échec" (FAILED), where the stored values put FAILED first.
 */

import React from 'react';
import { act, render } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';

vi.mock('../../common/download-func', () => ({ exportToExcel: vi.fn() }));

import BulkResultsTable from '../BulkResultsTable';

const FR_CA = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

const ROWS = [
  { objectKey: 'failed.pdf', outcome: 'FAILED', kind: 'queue', detail: null },
  { objectKey: 'held.pdf', outcome: 'HELD_BY_OTHER', kind: 'queue', detail: null },
];

describe('BulkResultsTable in French (Canada)', () => {
  it('sorts the Outcome column by the outcome shown', () => {
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR_CA}>
        <BulkResultsTable results={ROWS} exportName="results" />
      </IntlProvider>,
    );
    const table = createWrapper().findTable()!;
    act(() => table.findColumnSortingArea(2)!.click());
    expect(table.findRows().map((row) => row.findAll('a')[0]?.getElement().textContent)).toEqual(['held.pdf', 'failed.pdf']);
  });
});
