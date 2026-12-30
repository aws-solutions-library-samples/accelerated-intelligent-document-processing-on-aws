// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The revision history's fallback errors (shown when the server gives no reason) are catalog
 * text under fr-CA, with the revision label (`r3`) as data, and the English without a provider.
 * A reason the server sends is shown as it is.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { renderHookWithIntl } from '../../test-utils/renderWithIntl';
import { markedCatalog } from '../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
const graphql = vi.hoisted(() => vi.fn());
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));

import useConfigProfileRevisions from '../use-config-profile-revisions';

afterEach(() => {
  graphql.mockReset();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;
const failed = (name: string) => ({ data: { [name]: { success: false, error: null } } });

const CASES = [
  ['loadRevisions', 'listConfigProfileRevisions', ['p'], 'Failed to load revision history'],
  ['fetchRevisionConfig', 'getConfigProfileRevision', ['p', 3], 'Failed to load r3'],
  ['restoreRevision', 'restoreConfigProfileRevision', ['p', 3], 'Failed to restore r3'],
  ['labelRevision', 'labelConfigProfileRevision', ['p', 3, 'a', 'b'], 'Failed to update r3'],
  ['deleteRevision', 'deleteConfigProfileRevision', ['p', 3], 'Failed to delete r3'],
] as const;

describe('useConfigProfileRevisions text', () => {
  it.each(CASES)('%s: the English without a provider, the catalog under fr-CA (answer without a reason)', async (fn, op, args, english) => {
    graphql.mockResolvedValue(failed(op));
    const bare = renderHook(() => useConfigProfileRevisions());
    await act(async () => {
      await (bare.result.current[fn] as (...a: unknown[]) => Promise<unknown>)(...args);
    });
    expect(bare.result.current.error).toBe(english);

    // The catalog arrives asynchronously: call again until the text is the catalog's.
    const fr = renderHookWithIntl(() => useConfigProfileRevisions(), FR_CA);
    await vi.waitFor(async () => {
      await act(async () => {
        await (fr.result.current[fn] as (...a: unknown[]) => Promise<unknown>)(...args);
      });
      expect(fr.result.current.error).toContain('⟦');
    });
    const marked = english.replace(/r3$/, '').trimEnd();
    expect(fr.result.current.error).toContain(`⟦${marked}`);
    expect(fr.result.current.error).not.toBe(english);
    if (english.endsWith('r3')) expect(fr.result.current.error).toMatch(/r⟧3$/);
  });

  it.each(CASES)('%s: a request that throws gives the same fallback', async (fn, _op, args, english) => {
    graphql.mockRejectedValue(new Error('network'));
    const bare = renderHook(() => useConfigProfileRevisions());
    await act(async () => {
      await (bare.result.current[fn] as (...a: unknown[]) => Promise<unknown>)(...args);
    });
    expect(bare.result.current.error).toBe(english);
  });

  it('shows a reason the server sends as it is', async () => {
    graphql.mockResolvedValue({ data: { restoreConfigProfileRevision: { success: false, error: { message: 'Access denied: scope' } } } });
    const fr = renderHookWithIntl(() => useConfigProfileRevisions(), FR_CA);
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    await act(async () => {
      await fr.result.current.restoreRevision('p', 3);
    });
    expect(fr.result.current.error).toBe('Access denied: scope');
  });
});
