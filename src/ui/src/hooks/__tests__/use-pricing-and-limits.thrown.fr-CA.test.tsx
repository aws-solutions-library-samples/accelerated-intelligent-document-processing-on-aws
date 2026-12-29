// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The pricing and model limits hooks when the call itself throws, under `fr-CA` and then `en`. The
 * app's client throws an `{ errors: [...] }` object for a network failure or a reply that is not OK,
 * and a `UiError` when it has no ID token. The hooks keep what was thrown and word it at render with
 * PR 1's `getErrorMessage`: the object's message as sent (the server's generic error from the
 * catalog), and the `UiError` in the language chosen. As text, the object read « [object Object] ».
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { renderHookWithIntl } from '../../test-utils/renderWithIntl';
import { markedCatalog } from '../../test-utils/markedCatalog';
import { raisedErrorMessages, UiError } from '../utils/graphql-error';

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
const graphql = vi.hoisted(() => vi.fn());
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));

import usePricing from '../use-pricing';
import useModelConfigLimits from '../use-model-config-limits';

const fr = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

afterEach(() => {
  cleanup();
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = 'en';
  I18n.setLanguage('en');
});

type Result = { error: string | null; loading: boolean } & Record<string, unknown>;

const HOOKS = [
  {
    name: 'usePricing',
    useHook: () => usePricing() as unknown as Result,
    loadFailed: ['⟦Failed to load pricing: ⟧', 'Failed to load pricing: '],
    updateFailed: ['⟦Failed to update pricing: ⟧', 'Failed to update pricing: '],
    loaded: { data: { getPricing: { success: false, error: { message: 'x' } } } },
    update: (result: Result) => (result.updatePricing as (v: unknown) => Promise<unknown>)({ pricing: [] }),
  },
  {
    name: 'useModelConfigLimits',
    useHook: () => useModelConfigLimits() as unknown as Result,
    loadFailed: ['⟦Failed to load model config limits: ⟧', 'Failed to load model config limits: '],
    updateFailed: ['⟦Failed to update model config limits: ⟧', 'Failed to update model config limits: '],
    loaded: { data: { getModelConfigLimits: { success: false, error: { message: 'x' } } } },
    update: (result: Result) => (result.updateModelConfigLimits as (v: unknown) => Promise<unknown>)({ model_limits: [] }),
  },
];

describe.each(HOOKS)('$name when the call throws', ({ useHook, loadFailed, updateFailed, loaded, update }) => {
  it("shows the client's { errors } message as sent, not « [object Object] », in French then English", async () => {
    graphql.mockRejectedValue({ errors: [{ message: 'Request failed (503)', errorType: 'HttpError' }] });
    const view = renderHookWithIntl(useHook, fr);
    await waitFor(() => expect(view.result.current.error).toBe(`${loadFailed[0]}Request failed (503)`));
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe(`${loadFailed[1]}Request failed (503)`));
  });

  it("words the server's generic error in the { errors } object from the catalog", async () => {
    graphql.mockRejectedValue({ errors: [{ message: 'An unexpected server error occurred. Request ID: r-7' }] });
    const view = renderHookWithIntl(useHook, fr);
    await waitFor(() => expect(view.result.current.error).toBe(`${loadFailed[0]}⟦An unexpected server error occurred. Request ID: ⟧r-7`));
  });

  it("words the client's UiError in the language chosen", async () => {
    graphql.mockRejectedValue(new UiError(raisedErrorMessages.noIdToken, { client: 'restClient' }));
    const view = renderHookWithIntl(useHook, fr);
    await waitFor(() => expect(view.result.current.error).toBe(`${loadFailed[0]}restClient⟦: no Cognito id token available⟧`));
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe(`${loadFailed[1]}restClient: no Cognito id token available`));
  });

  it('words a thrown save the same way', async () => {
    graphql.mockResolvedValueOnce(loaded).mockRejectedValueOnce({ errors: [{ message: 'Request failed (500)', errorType: 'HttpError' }] });
    const view = renderHookWithIntl(useHook, fr);
    await waitFor(() => expect(view.result.current.loading).toBe(false));
    await act(async () => {
      await update(view.result.current);
    });
    expect(view.result.current.error).toBe(`${updateFailed[0]}Request failed (500)`);
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe(`${updateFailed[1]}Request failed (500)`));
  });
});
