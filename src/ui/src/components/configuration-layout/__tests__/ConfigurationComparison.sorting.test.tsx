// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The configuration comparison's Field column sorts. Its header was drawn as sortable, but
 * the table wired no sorting, so a click changed nothing. The fields open in path order,
 * collated in the UI's language: in French (Canada) "côte" before "coté", which the browser's
 * English collation the list used put the other way round.
 */

import React from 'react';
import { act, render } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { describe, expect, it } from 'vitest';

import ConfigurationComparison from '../ConfigurationComparison';

const CONFIGS = {
  left: { coté: 'a', côte: 'a', alpha: 'a' },
  right: { coté: 'b', côte: 'b', alpha: 'b' },
};

const renderComparison = () => {
  const { container } = render(
    <IntlProvider locale="fr-CA" defaultLocale="en" messages={{}}>
      <ConfigurationComparison versions={['left', 'right']} configs={CONFIGS} />
    </IntlProvider>,
  );
  return createWrapper(container).findTable()!;
};

const fields = (table: ReturnType<typeof renderComparison>) =>
  table.findRows().map((_, i) => table.findBodyCell(i + 1, 1)!.getElement().textContent);

describe('ConfigurationComparison sorting', () => {
  it('lists the fields in path order, collated in the UI language', () => {
    expect(fields(renderComparison())).toEqual(['alpha', 'côte', 'coté']);
  });

  it('sorts by field when the header is clicked, both ways', () => {
    const table = renderComparison();
    act(() => table.findColumnSortingArea(1)!.click());
    expect(fields(table)).toEqual(['alpha', 'côte', 'coté']);
    act(() => table.findColumnSortingArea(1)!.click());
    expect(fields(table)).toEqual(['coté', 'côte', 'alpha']);
  });
});
