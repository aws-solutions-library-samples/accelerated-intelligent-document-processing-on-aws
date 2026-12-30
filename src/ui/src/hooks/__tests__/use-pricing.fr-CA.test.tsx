// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The pricing hook's error under `fr-CA`: the sentence comes from the catalog, the server's
 * reason stays as the server sent it, and the error follows a language switch because the hook
 * keeps what happened and formats it while it renders.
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

afterEach(() => {
  cleanup();
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

describe('usePricing errors', () => {
  it('formats the load error in French, keeps the server reason, and follows a language switch', async () => {
    graphql.mockResolvedValue({ data: { getPricing: { success: false, error: { message: 'Denied by the server' } } } });
    const view = renderHookWithIntl(() => usePricing(), fr);
    await waitFor(() => expect(view.result.current.error).toBe('⟦Failed to load pricing: ⟧Denied by the server'));

    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to load pricing: Denied by the server'));
  });

  it('uses the catalog for the sentence when the server gave no reason', async () => {
    graphql.mockResolvedValue({ data: { getPricing: { success: false } } });
    const view = renderHookWithIntl(() => usePricing(), fr);
    await waitFor(() => expect(view.result.current.error).toBe('⟦Failed to load pricing: ⟧⟦Failed to load pricing⟧'));
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to load pricing: Failed to load pricing'));
  });

  it('formats an update failure in French and then in English', async () => {
    graphql
      .mockResolvedValueOnce({ data: { getPricing: { success: false, error: { message: 'x' } } } })
      .mockResolvedValueOnce({ data: { updatePricing: { success: false, error: { message: 'Invalid limits' } } } });
    const view = renderHookWithIntl(() => usePricing(), fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await view.result.current.updatePricing({ pricing: [] });
    });
    expect(view.result.current.error).toBe('⟦Failed to update pricing: ⟧Invalid limits');
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to update pricing: Invalid limits'));
  });
});
