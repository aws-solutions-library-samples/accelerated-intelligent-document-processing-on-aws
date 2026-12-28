// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * An agent's result table sorts by a column the agent marked sortable. Its headers were drawn
 * as sortable, but the table wired no sorting (and a row keeps its values under `data`, which a
 * plain `sortingField` cannot reach), so a click changed nothing. The sort orders every row
 * before the table paginates, collates text in the UI's language, and keeps numbers numeric.
 */

import React from 'react';
import { act, render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it } from 'vitest';

import TableDisplay from '../TableDisplay';

const TABLE = {
  headers: [
    { id: 'name', label: 'Name', sortable: true },
    { id: 'amount', label: 'Amount', sortable: true },
  ],
  // Twelve rows: two pages at the default page size of ten.
  rows: [
    { id: 'r1', data: { name: 'coté', amount: 9 } },
    { id: 'r2', data: { name: 'côte', amount: 100 } },
    ...Array.from({ length: 10 }, (_, i) => ({ id: `z${i}`, data: { name: `zz${i}`, amount: 10 + i } })),
  ],
};

const renderTable = () => {
  const { container } = render(
    <IntlProvider locale="fr-CA" defaultLocale="en" messages={{}}>
      <TableDisplay tableData={TABLE} />
    </IntlProvider>,
  );
  return createWrapper(container).findTable()!;
};

const column = (table: ReturnType<typeof renderTable>, index: number) =>
  table.findRows().map((_, i) => table.findBodyCell(i + 1, index)!.getElement().textContent);

describe('TableDisplay sorting', () => {
  it('sorts a text column in the UI language', () => {
    const table = renderTable();
    act(() => table.findColumnSortingArea(1)!.click());
    expect(column(table, 1).slice(0, 2)).toEqual(['côte', 'coté']);
  });

  it('sorts every row before paginating, and keeps numbers in numeric order', () => {
    const table = renderTable();
    act(() => table.findColumnSortingArea(2)!.click());
    act(() => table.findColumnSortingArea(2)!.click());
    // Descending: 100 is on the second page unsorted, and as text "100" would sort below "19".
    expect(column(table, 2).slice(0, 3)).toEqual(['100', '19', '18']);
    expect(column(table, 2)).toHaveLength(10);
  });
});
