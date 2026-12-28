// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The errors `useConfigurationVersions` words itself (a request that came back empty or without a
 * reason, and the three refusals of a new profile's name) and the two of `useConfigurationLibrary`:
 * the English without a provider, catalog text under fr-CA, with the profile name as given.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { createIntl, type IntlShape } from 'react-intl';
import { getErrorMessage } from '../../utils/errorUtils';
import { renderHookWithIntl } from '../../test-utils/renderWithIntl';
import { markedCatalog } from '../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../use-configuration', () => ({ default: () => ({ updateConfiguration: vi.fn() }) }));
vi.mock('../use-user-role', () => ({ default: () => ({ allowedConfigVersions: null }) }));
vi.mock('../../graphql/generated', () => ({
  getConfigVersions: 'getConfigVersions',
  getConfigVersion: 'getConfigVersion',
  setActiveVersion: 'setActiveVersion',
  deleteConfigVersion: 'deleteConfigVersion',
  listConfigurationLibrary: 'listConfigurationLibrary',
  getConfigurationLibraryFile: 'getConfigurationLibraryFile',
}));

import useConfigurationVersions from '../use-configuration-versions';
import useConfigurationLibrary from '../use-configuration-library';

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;
const VERSIONS = [{ versionName: 'lending', isActive: true }];

beforeEach(() => {
  graphql.mockReset();
  graphql.mockResolvedValue({ data: { getConfigVersions: { success: true, versions: VERSIONS } } });
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

/** The error's message: its English as raised, or, given `intl`, as the screen words it (a `UiError` is worded where shown). */
const message = async (run: () => Promise<unknown>, intl?: IntlShape): Promise<string> => {
  try {
    await run();
  } catch (err) {
    return getErrorMessage(err, intl);
  }
  return '';
};
const frIntl = () => createIntl({ locale: 'fr-CA', messages: markedCatalog() as Record<string, string> });

describe('useConfigurationVersions errors', () => {
  it('words the refusals of a new profile name', async () => {
    const bare = renderHook(() => useConfigurationVersions());
    await waitFor(() => expect(bare.result.current.versions).toHaveLength(1));
    const save = (name: string) => bare.result.current.saveAsNewVersion({}, name, '');
    expect((await save('default')).error).toBe('Cannot create version "default" - this name is reserved. Please use a different name.');
    expect((await save('lending')).error).toBe(
      'Cannot create version "lending" - this name is already used by the active version. Please change the active version first or use a different name.',
    );

    const fr = renderHookWithIntl(() => useConfigurationVersions(), FR_CA);
    await waitFor(() => expect(fr.result.current.versions).toHaveLength(1));
    await vi.waitFor(async () => {
      expect((await fr.result.current.saveAsNewVersion({}, 'default', '')).error).toContain('⟦');
    });
    expect((await fr.result.current.saveAsNewVersion({}, 'default', '')).error).toBe(
      '⟦Cannot create version "default" - this name is reserved. Please use a different name.⟧',
    );
    expect((await fr.result.current.saveAsNewVersion({}, 'lending', '')).error).toBe(
      '⟦Cannot create version "⟧lending⟦" - this name is already used by the active version. Please change the active version first or use a different name.⟧',
    );
  });

  it('words the name-taken refusal with the name as given', async () => {
    graphql.mockResolvedValue({
      data: { getConfigVersions: { success: true, versions: [{ versionName: 'lending', isActive: false }] } },
    });
    const bare = renderHook(() => useConfigurationVersions());
    await waitFor(() => expect(bare.result.current.versions).toHaveLength(1));
    expect((await bare.result.current.saveAsNewVersion({}, 'lending', '')).error).toBe(
      'A configuration profile named "lending" already exists. Please choose a different name.',
    );
    const fr = renderHookWithIntl(() => useConfigurationVersions(), FR_CA);
    await waitFor(() => expect(fr.result.current.versions).toHaveLength(1));
    await vi.waitFor(async () => {
      expect((await fr.result.current.saveAsNewVersion({}, 'lending', '')).error).toContain('⟦');
    });
    expect((await fr.result.current.saveAsNewVersion({}, 'lending', '')).error).toBe(
      '⟦A configuration profile named "⟧lending⟦" already exists. Please choose a different name.⟧',
    );
  });

  it.each([
    ['fetchVersion', 'getConfigVersion', ['lending'], 'Failed to fetch version'],
    ['setActiveVersion', 'setActiveVersion', ['lending'], 'Failed to set active version'],
    ['deleteVersion', 'deleteConfigVersion', ['lending'], 'Failed to delete version'],
  ] as const)('%s: the fallback when the server gives no reason', async (fn, op, args, english) => {
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      query === op
        ? { data: { [op]: { success: false, error: null } } }
        : { data: { getConfigVersions: { success: true, versions: VERSIONS } } },
    );
    const bare = renderHook(() => useConfigurationVersions());
    await waitFor(() => expect(bare.result.current.versions).toHaveLength(1));
    expect(await message(() => (bare.result.current[fn] as (...a: unknown[]) => Promise<unknown>)(...args))).toBe(english);

    const fr = renderHookWithIntl(() => useConfigurationVersions(), FR_CA);
    await waitFor(() => expect(fr.result.current.versions).toHaveLength(1));
    await vi.waitFor(async () => {
      expect(await message(() => (fr.result.current[fn] as (...a: unknown[]) => Promise<unknown>)(...args), frIntl())).toBe(`⟦${english}⟧`);
    });
  });

  it('words an empty delete answer and an empty or failed list', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      query === 'deleteConfigVersion' ? { data: { deleteConfigVersion: null } } : { data: { getConfigVersions: null } },
    );
    const bare = renderHook(() => useConfigurationVersions());
    await waitFor(() => expect(bare.result.current.error).toBe('No response received from fetch versions operation'));
    expect(await message(() => bare.result.current.deleteVersion('lending'))).toBe('No response received from delete operation');

    const fr = renderHookWithIntl(() => useConfigurationVersions(), FR_CA);
    await vi.waitFor(async () => {
      await act(async () => {
        await fr.result.current.fetchVersions();
      });
      expect(fr.result.current.error).toBe('⟦No response received from fetch versions operation⟧');
    });
    expect(await message(() => fr.result.current.deleteVersion('lending'), frIntl())).toBe('⟦No response received from delete operation⟧');
  });

  it('words a list that failed with no reason', async () => {
    graphql.mockResolvedValue({ data: { getConfigVersions: { success: false, error: null } } });
    const bare = renderHook(() => useConfigurationVersions());
    await waitFor(() => expect(bare.result.current.error).toBe('Failed to fetch versions'));
    const fr = renderHookWithIntl(() => useConfigurationVersions(), FR_CA);
    await vi.waitFor(async () => {
      await act(async () => {
        await fr.result.current.fetchVersions();
      });
      expect(fr.result.current.error).toBe('⟦Failed to fetch versions⟧');
    });
  });
});

describe('useConfigurationLibrary errors', () => {
  it.each([
    ['listConfigurations', 'listConfigurationLibrary', ['*'], 'Failed to list configurations'],
    ['getFile', 'getConfigurationLibraryFile', ['p', 'c', 'f'], 'Failed to get file'],
  ] as const)('%s: the fallback when the server gives no reason', async (fn, op, args, english) => {
    graphql.mockResolvedValue({ data: { [op]: { success: false, error: null } } });
    const bare = renderHook(() => useConfigurationLibrary());
    await act(async () => {
      await (bare.result.current[fn] as (...a: unknown[]) => Promise<unknown>)(...args);
    });
    expect(bare.result.current.error).toBe(english);

    const fr = renderHookWithIntl(() => useConfigurationLibrary(), FR_CA);
    await vi.waitFor(async () => {
      await act(async () => {
        await (fr.result.current[fn] as (...a: unknown[]) => Promise<unknown>)(...args);
      });
      expect(fr.result.current.error).toBe(`⟦${english}⟧`);
    });
  });
});
