// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Configuration Profiles table's Type column sorts by the badge shown, in the UI's
 * language. In French (Canada), with the real catalog, a managed profile ("Géré") sorts before
 * a custom one ("Personnalisé"), where ordering by the words managed and custom put custom
 * first.
 */

import React from 'react';
import { act, render } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { describe, expect, it } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import ConfigurationVersionsTable from '../ConfigurationVersionsTable';

const FR_CA = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

// The custom profile is newer and first by name, so neither the default order nor a name
// sort puts the managed one first.
const PROFILES = [
  {
    versionName: 'a-custom',
    createdAt: '2026-08-29T10:00:00Z',
    updatedAt: '2026-08-29T16:02:00Z',
    latestRevision: 1,
    publishedRevision: 1,
  },
  {
    versionName: 'z-managed',
    managed: true,
    createdAt: '2026-08-28T20:00:00Z',
    updatedAt: '2026-08-28T20:00:00Z',
    latestRevision: 1,
    publishedRevision: 1,
  },
];

describe('ConfigurationVersionsTable in French (Canada)', () => {
  it('sorts the Type column by the badge shown', () => {
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR_CA}>
        <ConfigurationVersionsTable versions={PROFILES} />
      </IntlProvider>,
    );
    const table = createWrapper().findTable()!;
    const names = () => table.findRows().map((row) => /a-custom|z-managed/.exec(row.getElement().textContent ?? '')?.[0]);
    expect(names()).toEqual(['a-custom', 'z-managed']);

    // The header row's cells: the selection column, then the data columns.
    const headerCells = [...table.getElement().querySelectorAll('thead tr > *')];
    const type = headerCells.findIndex((cell) => cell.textContent === FR_CA['configuration.versionsTable.columnType']) + 1;
    expect(type).toBeGreaterThan(1);
    act(() => table.findColumnSortingArea(type)!.click());
    expect(names()).toEqual(['z-managed', 'a-custom']);
  });
});
