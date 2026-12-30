// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The pricing hook's remaining error branches: the restore failure, the update failure the
 * server gave no reason for, and a response that cannot be read, each shown under `fr-CA` as catalog text.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { renderHookWithIntl } from '../../test-utils/renderWithIntl';
import { markedCatalog } from '../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
const graphql = vi.hoisted(() => vi.fn());
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));

import usePricing from '../use-pricing';

const fr = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const loadFails = { data: { getPricing: { success: false, error: { message: 'x' } } } };

afterEach(() => {
  cleanup();
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

describe('usePricing branches', () => {
  it('formats a restore failure with the server reason in French and then in English', async () => {
    graphql
      .mockResolvedValueOnce(loadFails)
      .mockResolvedValueOnce({ data: { restoreDefaultPricing: { success: false, error: { message: 'Restore denied' } } } });
    const view = renderHookWithIntl(() => usePricing(), fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await view.result.current.restoreDefaultPricing();
    });
    expect(view.result.current.error).toBe('⟦Failed to restore default pricing: ⟧Restore denied');
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to restore default pricing: Restore denied'));
  });

  it('uses the catalog for the restore sentence and its fallback reason when the server gave no reason', async () => {
    graphql.mockResolvedValueOnce(loadFails).mockResolvedValueOnce({ data: { restoreDefaultPricing: { success: false } } });
    const view = renderHookWithIntl(() => usePricing(), fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await view.result.current.restoreDefaultPricing();
    });
    expect(view.result.current.error).toBe('⟦Failed to restore default pricing: ⟧⟦Failed to restore default pricing⟧');
  });

  it('uses the catalog for the update sentence and its fallback reason when the server gave no reason', async () => {
    graphql.mockResolvedValueOnce(loadFails).mockResolvedValueOnce({ data: { updatePricing: { success: false } } });
    const view = renderHookWithIntl(() => usePricing(), fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await view.result.current.updatePricing({ pricing: [] });
    });
    expect(view.result.current.error).toBe('⟦Failed to update pricing: ⟧⟦Failed to update pricing⟧');
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to update pricing: Failed to update pricing'));
  });

  it('uses the catalog for the parse-failure reason when the response cannot be read', async () => {
    graphql.mockResolvedValue({ data: { getPricing: { success: true, pricing: 'not json', defaultPricing: 'not json' } } });
    const view = renderHookWithIntl(() => usePricing(), fr);
    await waitFor(() =>
      expect(view.result.current.error).toBe('⟦Failed to load pricing: ⟧⟦Failed to parse pricing data from server response⟧'),
    );
    view.setLocale('en');
    await waitFor(() =>
      expect(view.result.current.error).toBe('Failed to load pricing: Failed to parse pricing data from server response'),
    );
  });

  it('words the generic server error of a failed update in French and then leaves it as sent in English', async () => {
    graphql.mockResolvedValueOnce(loadFails).mockResolvedValueOnce({
      data: { updatePricing: { success: false, error: { message: 'An unexpected server error occurred. Request ID: r-1' } } },
    });
    const view = renderHookWithIntl(() => usePricing(), fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await view.result.current.updatePricing({ pricing: [] });
    });
    expect(view.result.current.error).toBe('⟦Failed to update pricing: ⟧⟦An unexpected server error occurred. Request ID: ⟧r-1');
    view.setLocale('en');
    await waitFor(() =>
      expect(view.result.current.error).toBe('Failed to update pricing: An unexpected server error occurred. Request ID: r-1'),
    );
  });
});
