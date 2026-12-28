// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The date format hints: the start and end date fields of a date range (Bulk skip, the date
 * range dialog) and a table filter's date field show the catalog's hint under `fr-CA` and
 * today's `YYYY/MM/DD` under `en`.
 */
import React from 'react';
import { screen } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import DateRangeFields from '../DateRangeFields';
import { PropertyFilterDateForm } from '../property-filter';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const FR = {
  'common.dateRangeFields.startDate': 'Date de début',
  'common.dateRangeFields.dateFormat': 'AAAA/MM/JJ',
  'common.propertyFilter.datePlaceholder': 'AAAA/MM/JJ',
};
const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR } as const;
const RANGE = { startDate: '', startTime: '00:00:00', endDate: '', endTime: '23:59:59' };

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the date format hints under fr-CA', () => {
  it('reads the catalog hint under both date fields of a range and in their placeholders', async () => {
    renderWithIntl(<DateRangeFields value={RANGE} onChange={() => undefined} />, FR_CA);

    expect(await screen.findByText('Date de début')).toBeInTheDocument();
    expect(screen.getAllByText('AAAA/MM/JJ')).toHaveLength(2);
    expect(screen.getAllByPlaceholderText('AAAA/MM/JJ')).toHaveLength(2);
    expect(screen.queryByText('YYYY/MM/DD')).toBeNull();
    expect(screen.queryByPlaceholderText('YYYY/MM/DD')).toBeNull();
  });

  it("reads the catalog placeholder in a table filter's date field", async () => {
    renderWithIntl(<PropertyFilterDateForm value={null} operator="=" onChange={() => undefined} />, FR_CA);

    expect(await screen.findByPlaceholderText('AAAA/MM/JJ')).toBeInTheDocument();
    expect(screen.queryByPlaceholderText('YYYY/MM/DD')).toBeNull();
  });
});

describe('the date format hints under en', () => {
  it("reads today's hint under both date fields and in their placeholders", () => {
    renderWithIntl(<DateRangeFields value={RANGE} onChange={() => undefined} />);

    expect(screen.getAllByText('YYYY/MM/DD')).toHaveLength(2);
    expect(screen.getAllByPlaceholderText('YYYY/MM/DD')).toHaveLength(2);
  });

  it("reads today's placeholder in a table filter's date field", () => {
    renderWithIntl(<PropertyFilterDateForm value={null} operator="=" onChange={() => undefined} />);

    expect(screen.getByPlaceholderText('YYYY/MM/DD')).toBeInTheDocument();
  });
});
