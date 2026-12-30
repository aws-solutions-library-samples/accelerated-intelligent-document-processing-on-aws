// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Model Limits hook's error under `fr-CA`: the sentence comes from the catalog, the server's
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

import useModelConfigLimits from '../use-model-config-limits';

const fr = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

afterEach(() => {
  cleanup();
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

describe('useModelConfigLimits errors', () => {
  it('formats the load error in French, keeps the server reason, and follows a language switch', async () => {
    graphql.mockResolvedValue({ data: { getModelConfigLimits: { success: false, error: { message: 'Denied by the server' } } } });
    const view = renderHookWithIntl(() => useModelConfigLimits(), fr);
    await waitFor(() => expect(view.result.current.error).toBe('⟦Failed to load model config limits: ⟧Denied by the server'));

    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to load model config limits: Denied by the server'));
  });

  it('uses the catalog for the sentence when the server gave no reason', async () => {
    graphql.mockResolvedValue({ data: { getModelConfigLimits: { success: false } } });
    const view = renderHookWithIntl(() => useModelConfigLimits(), fr);
    await waitFor(() =>
      expect(view.result.current.error).toBe('⟦Failed to load model config limits: ⟧⟦Failed to load model config limits⟧'),
    );
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to load model config limits: Failed to load model config limits'));
  });

  it('formats an update failure in French and then in English', async () => {
    graphql
      .mockResolvedValueOnce({ data: { getModelConfigLimits: { success: false, error: { message: 'x' } } } })
      .mockResolvedValueOnce({ data: { updateModelConfigLimits: { success: false, error: { message: 'Invalid limits' } } } });
    const view = renderHookWithIntl(() => useModelConfigLimits(), fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await view.result.current.updateModelConfigLimits({ model_limits: [] });
    });
    expect(view.result.current.error).toBe('⟦Failed to update model config limits: ⟧Invalid limits');
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to update model config limits: Invalid limits'));
  });
});
