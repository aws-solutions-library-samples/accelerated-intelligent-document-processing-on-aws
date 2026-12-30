// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The text `useConfiguration` produces (its load and save errors and the "saved with notes" notification)
 * is catalog text under fr-CA and the English without a provider. A reason the server sends, and the
 * profile name, are shown as they are.
 */

import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { renderHookWithIntl } from '../../test-utils/renderWithIntl';
import { markedCatalog } from '../../test-utils/markedCatalog';
import { AppContext, type AppContextValue } from '../../contexts/app';

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../graphql/generated', () => ({ getConfigVersion: 'getConfigVersion', updateConfiguration: 'updateConfiguration' }));

import useConfiguration from '../use-configuration';

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const profile = (over: Record<string, unknown>) => ({
  data: { getConfigVersion: { success: true, Schema: '{"type":"object"}', Default: '{}', Custom: '{}', ...over } },
});

beforeEach(() => {
  graphql.mockReset();
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

/** Waits for the fixture catalog (it arrives asynchronously) by running `act` until the text is marked. */
const untilMarked = (run: () => Promise<unknown>, read: () => string | null) =>
  vi.waitFor(async () => {
    await act(async () => {
      await run();
    });
    expect(read()).toContain('⟦');
  });

describe('useConfiguration text', () => {
  it.each([
    [
      { success: false },
      'Failed to load configuration: Failed to load configuration',
      '⟦Failed to load configuration: ⟧⟦Failed to load configuration⟧',
    ],
    [
      { Schema: 'null' },
      'Failed to load configuration: Invalid schema data structure object',
      '⟦Failed to load configuration: ⟧⟦Invalid schema data structure ⟧object',
    ],
    [
      { Default: 'null' },
      'Failed to load configuration: Invalid default configuration data structure',
      '⟦Failed to load configuration: ⟧⟦Invalid default configuration data structure⟧',
    ],
  ])('load error %#: English without a provider, catalog under fr-CA', async (over, english, french) => {
    graphql.mockResolvedValue(profile(over));
    const bare = renderHook(() => useConfiguration('p'));
    await waitFor(() => expect(bare.result.current.error).toBe(english));

    const fr = renderHookWithIntl(() => useConfiguration(null), FR_CA);
    await untilMarked(
      () => fr.result.current.fetchConfiguration('p'),
      () => fr.result.current.error,
    );
    expect(fr.result.current.error).toBe(french);
  });

  it('shows the server reason after the catalog text', async () => {
    graphql.mockResolvedValue(profile({ success: false, error: { message: 'Access denied: scope' } }));
    const fr = renderHookWithIntl(() => useConfiguration(null), FR_CA);
    await untilMarked(
      () => fr.result.current.fetchConfiguration('p'),
      () => fr.result.current.error,
    );
    expect(fr.result.current.error).toBe('⟦Failed to load configuration: ⟧Access denied: scope');
  });

  it('words a failed save with the profile name as given, and a reasonless one from the catalog', async () => {
    graphql.mockResolvedValue({ data: { updateConfiguration: { success: false } } });
    const bare = renderHook(() => useConfiguration(null));
    await act(async () => {
      expect(await bare.result.current.updateConfiguration('lending', {})).toBe(false);
    });
    expect(bare.result.current.error).toBe('Failed to update configuration for version lending: Failed to update configuration');

    const fr = renderHookWithIntl(() => useConfiguration(null), FR_CA);
    await untilMarked(
      () => fr.result.current.updateConfiguration('lending', {}),
      () => fr.result.current.error,
    );
    expect(fr.result.current.error).toBe('⟦Failed to update configuration for version ⟧lending⟦: ⟧⟦Failed to update configuration⟧');
  });

  it('words a refused save from the catalog', async () => {
    graphql.mockRejectedValue({ errors: [{ message: 'Unauthorized: updateConfiguration', errorType: 'Unauthorized' }] });
    const messages: string[] = [];
    const app = { setErrorMessage: (m: string) => messages.push(m), setSuccessMessage: vi.fn() } as unknown as AppContextValue;
    const wrapper = ({ children }: { children: React.ReactNode }) => <AppContext.Provider value={app}>{children}</AppContext.Provider>;

    const bare = renderHook(() => useConfiguration(null), { wrapper });
    await act(async () => {
      await bare.result.current.updateConfiguration('p', {});
    });
    expect(messages[0]).toBe(
      'You do not have permission to save the configuration. If your account is new, ask an administrator to assign it a role.',
    );

    const fr = renderHookWithIntl(() => useConfiguration(null), { ...FR_CA, wrapper });
    await vi.waitFor(async () => {
      await act(async () => {
        await fr.result.current.updateConfiguration('p', {});
      });
      expect(messages[messages.length - 1]).toContain('⟦');
    });
    expect(messages[messages.length - 1]).toContain('⟦save the configuration⟧');
  });

  it('words the notification of a save that carries notes', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      query === 'updateConfiguration' ? { data: { updateConfiguration: { success: true, warnings: ['A.', 'B.'] } } } : profile({}),
    );
    const sent: string[] = [];
    const app = { setSuccessMessage: (m: string) => sent.push(m), setErrorMessage: vi.fn() } as unknown as AppContextValue;
    const wrapper = ({ children }: { children: React.ReactNode }) => <AppContext.Provider value={app}>{children}</AppContext.Provider>;

    const bare = renderHook(() => useConfiguration(null), { wrapper });
    await act(async () => {
      await bare.result.current.updateConfiguration('p', {});
    });
    expect(sent[0]).toBe('Configuration saved. Note: A. B.');

    const fr = renderHookWithIntl(() => useConfiguration(null), { ...FR_CA, wrapper });
    await vi.waitFor(async () => {
      await act(async () => {
        await fr.result.current.updateConfiguration('p', {});
      });
      expect(sent[sent.length - 1]).toContain('⟦');
    });
    expect(sent[sent.length - 1]).toBe('⟦Configuration saved. Note: ⟧A. B.');
  });

  it('words a coded warning the server sends with a saved configuration, and leaves any other as sent', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      query === 'updateConfiguration'
        ? { data: { updateConfiguration: { success: true, warnings: ['BAD_ARGUMENT: the rule is empty.', 'B.'] } } }
        : profile({}),
    );
    const sent: string[] = [];
    const app = { setSuccessMessage: (m: string) => sent.push(m), setErrorMessage: vi.fn() } as unknown as AppContextValue;
    const wrapper = ({ children }: { children: React.ReactNode }) => <AppContext.Provider value={app}>{children}</AppContext.Provider>;

    const bare = renderHook(() => useConfiguration(null), { wrapper });
    await act(async () => {
      await bare.result.current.updateConfiguration('p', {});
    });
    expect(sent[0]).toBe('Configuration saved. Note: BAD_ARGUMENT: the rule is empty. B.');

    const fr = renderHookWithIntl(() => useConfiguration(null), { ...FR_CA, wrapper });
    await vi.waitFor(async () => {
      await act(async () => {
        await fr.result.current.updateConfiguration('p', {});
      });
      expect(sent[sent.length - 1]).toContain('⟦');
    });
    expect(sent[sent.length - 1]).toBe('⟦Configuration saved. Note: ⟧⟦BAD_ARGUMENT: ⟧the rule is empty. B.');
  });
});
