// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The size and date texts of the file upload and the file tokens. Under `en` the sizes are
 * Cloudscape's default text ("3.33 MB") and the date formatter is left to Cloudscape; under
 * `fr-CA` the number and the unit follow the catalog and the locale.
 */
import { renderHook } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { I18n } from 'aws-amplify/utils';
import { renderHookWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

import useFileTokenFormatters from '../useFileTokenFormatters';

const FR = {
  'common.fileSize.kb': '{size} Ko',
  'common.fileSize.mb': '{size} Mo',
  'common.fileSize.gb': '{size} Go',
  'common.fileSize.tb': '{size} To',
};

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('useFileTokenFormatters under en', () => {
  // Cloudscape's own text: `(size / 1000).toFixed(2)` and the unit, decimal steps.
  it.each([
    [0, '0.00 KB'],
    [1500, '1.50 KB'],
    [999_999, '1000.00 KB'],
    [3_330_000, '3.33 MB'],
    [2_500_000_000, '2.50 GB'],
    [4_000_000_000_000, '4.00 TB'],
  ])('writes %d bytes as today’s text', (bytes, expected) => {
    const { result } = renderHook(() => useFileTokenFormatters(), { wrapper: English });
    expect(result.current.formatFileSize(bytes)).toBe(expected);
  });

  it('leaves the date to Cloudscape', () => {
    const { result } = renderHook(() => useFileTokenFormatters(), { wrapper: English });
    expect(result.current.formatFileLastModified).toBeUndefined();
  });
});

describe('useFileTokenFormatters under fr-CA', () => {
  const options = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR } as const;

  it('uses the locale’s decimal mark and the catalog’s unit', async () => {
    const { result } = renderHookWithIntl(() => useFileTokenFormatters(), options);
    await vi.waitFor(() => expect(result.current.formatFileSize(3_330_000)).toBe('3,33 Mo'));
    expect(result.current.formatFileSize(1500)).toBe('1,50 Ko');
    expect(result.current.formatFileSize(2_500_000_000)).toBe('2,50 Go');
    expect(result.current.formatFileSize(4_000_000_000_000)).toBe('4,00 To');
  });

  it('formats the date in the locale', async () => {
    const { result } = renderHookWithIntl(() => useFileTokenFormatters(), options);
    await vi.waitFor(() => expect(result.current.formatFileLastModified).toBeDefined());
    const date = new Date(2026, 9, 30, 17, 40, 5);
    expect(result.current.formatFileLastModified?.(date)).toBe(date.toLocaleString('fr-CA'));
  });
});
