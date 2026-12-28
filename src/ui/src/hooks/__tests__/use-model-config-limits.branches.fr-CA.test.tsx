// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Model Limits hook's remaining error branches: the restore failure, the update failure the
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

import useModelConfigLimits from '../use-model-config-limits';

const fr = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const loadFails = { data: { getModelConfigLimits: { success: false, error: { message: 'x' } } } };

afterEach(() => {
  cleanup();
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

describe('useModelConfigLimits branches', () => {
  it('formats a restore failure with the server reason in French and then in English', async () => {
    graphql
      .mockResolvedValueOnce(loadFails)
      .mockResolvedValueOnce({ data: { restoreDefaultModelConfigLimits: { success: false, error: { message: 'Restore denied' } } } });
    const view = renderHookWithIntl(() => useModelConfigLimits(), fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await view.result.current.restoreDefaultModelConfigLimits();
    });
    expect(view.result.current.error).toBe('⟦Failed to restore default model config limits: ⟧Restore denied');
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe('Failed to restore default model config limits: Restore denied'));
  });

  it('uses the catalog for the restore sentence and its fallback reason when the server gave no reason', async () => {
    graphql.mockResolvedValueOnce(loadFails).mockResolvedValueOnce({ data: { restoreDefaultModelConfigLimits: { success: false } } });
    const view = renderHookWithIntl(() => useModelConfigLimits(), fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await view.result.current.restoreDefaultModelConfigLimits();
    });
    expect(view.result.current.error).toBe(
      '⟦Failed to restore default model config limits: ⟧⟦Failed to restore default model config limits⟧',
    );
  });

  it('uses the catalog for the update sentence and its fallback reason when the server gave no reason', async () => {
    graphql.mockResolvedValueOnce(loadFails).mockResolvedValueOnce({ data: { updateModelConfigLimits: { success: false } } });
    const view = renderHookWithIntl(() => useModelConfigLimits(), fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await view.result.current.updateModelConfigLimits({ model_limits: [] });
    });
    expect(view.result.current.error).toBe('⟦Failed to update model config limits: ⟧⟦Failed to update model config limits⟧');
    view.setLocale('en');
    await waitFor(() =>
      expect(view.result.current.error).toBe('Failed to update model config limits: Failed to update model config limits'),
    );
  });

  it('uses the catalog for the parse-failure reason when the response cannot be read', async () => {
    graphql.mockResolvedValue({
      data: { getModelConfigLimits: { success: true, modelConfigLimits: 'not json', defaultModelConfigLimits: 'not json' } },
    });
    const view = renderHookWithIntl(() => useModelConfigLimits(), fr);
    await waitFor(() =>
      expect(view.result.current.error).toBe(
        '⟦Failed to load model config limits: ⟧⟦Failed to parse model config limits from server response⟧',
      ),
    );
    view.setLocale('en');
    await waitFor(() =>
      expect(view.result.current.error).toBe(
        'Failed to load model config limits: Failed to parse model config limits from server response',
      ),
    );
  });

  it('words the generic server error of a failed update in French and then leaves it as sent in English', async () => {
    graphql.mockResolvedValueOnce(loadFails).mockResolvedValueOnce({
      data: { updateModelConfigLimits: { success: false, error: { message: 'An unexpected server error occurred. Request ID: r-1' } } },
    });
    const view = renderHookWithIntl(() => useModelConfigLimits(), fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await view.result.current.updateModelConfigLimits({ model_limits: [] });
    });
    expect(view.result.current.error).toBe(
      '⟦Failed to update model config limits: ⟧⟦An unexpected server error occurred. Request ID: ⟧r-1',
    );
    view.setLocale('en');
    await waitFor(() =>
      expect(view.result.current.error).toBe('Failed to update model config limits: An unexpected server error occurred. Request ID: r-1'),
    );
  });
});
