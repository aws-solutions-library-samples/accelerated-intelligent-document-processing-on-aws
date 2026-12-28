// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * A language switch changes the language of the configuration hooks' errors and sends no request:
 * the hooks keep what to say unformatted and word it where it is read, and their callbacks do not
 * change identity with the language (the revision history panel reloads when `loadRevisions`
 * changes, so a new identity would refetch on every switch).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { renderHookWithIntl } from '../../test-utils/renderWithIntl';
import { markedCatalog } from '../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../use-user-role', () => ({ default: () => ({ allowedConfigVersions: null }) }));

import useConfigProfileRevisions from '../use-config-profile-revisions';
import useConfiguration from '../use-configuration';
import useConfigurationVersions from '../use-configuration-versions';
import useConfigurationLibrary from '../use-configuration-library';

// Rendered in fr-CA with the marked catalog (a fixture catalog cannot be given for en), then switched to en.
const BOTH = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

beforeEach(() => {
  graphql.mockReset();
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

/** Switch to English. */
const toEnglish = async (view: { setLocale: (next: string) => void }, read: () => string | null) => {
  view.setLocale('en');
  await waitFor(() => expect(read()).not.toContain('⟦'));
};

/** Wait for the fr-CA catalog, which arrives asynchronously. */
const french = (read: () => string | null) => waitFor(() => expect(read()).toContain('⟦'));

describe('a language switch', () => {
  it('rewords the revision history error, keeps the callbacks and sends nothing', async () => {
    graphql.mockResolvedValue({ data: { restoreConfigProfileRevision: { success: false, error: null } } });
    const view = renderHookWithIntl(() => useConfigProfileRevisions(), BOTH);
    await act(async () => {
      await view.result.current.restoreRevision('p', 3);
    });
    await french(() => view.result.current.error);
    expect(view.result.current.error).toBe('⟦Failed to restore r⟧3');
    const { loadRevisions, restoreRevision } = view.result.current;
    const requests = graphql.mock.calls.length;

    await toEnglish(view, () => view.result.current.error);
    expect(view.result.current.error).toBe('Failed to restore r3');
    expect(view.result.current.loadRevisions).toBe(loadRevisions);
    expect(view.result.current.restoreRevision).toBe(restoreRevision);
    expect(graphql.mock.calls.length).toBe(requests);
  });

  it('rewords the configuration load error and loads nothing again', async () => {
    graphql.mockResolvedValue({ data: { getConfigVersion: { success: false, error: null } } });
    const view = renderHookWithIntl(() => useConfiguration('lending'), BOTH);
    await french(() => view.result.current.error);
    expect(view.result.current.error).toBe('⟦Failed to load configuration: ⟧⟦Failed to load configuration⟧');
    const requests = graphql.mock.calls.length;

    await toEnglish(view, () => view.result.current.error);
    expect(view.result.current.error).toBe('Failed to load configuration: Failed to load configuration');
    expect(graphql.mock.calls.length).toBe(requests);
  });

  it('rewords a failed save and keeps the server reason as sent', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      String(query).includes('updateConfiguration')
        ? { data: { updateConfiguration: { success: false, error: { message: 'Validation failed' } } } }
        : { data: { getConfigVersion: { success: true, Schema: '{"type":"object"}', Default: '{}', Custom: '{}' } } },
    );
    const view = renderHookWithIntl(() => useConfiguration(null), BOTH);
    await act(async () => {
      await view.result.current.updateConfiguration('lending', {});
    });
    await french(() => view.result.current.error);
    expect(view.result.current.error).toBe('⟦Failed to update configuration for version ⟧lending⟦: ⟧Validation failed');
    const requests = graphql.mock.calls.length;

    await toEnglish(view, () => view.result.current.error);
    expect(view.result.current.error).toBe('Failed to update configuration for version lending: Validation failed');
    expect(graphql.mock.calls.length).toBe(requests);
  });

  it('rewords the profile list error and reads the list only once', async () => {
    graphql.mockResolvedValue({ data: { getConfigVersions: null } });
    const view = renderHookWithIntl(() => useConfigurationVersions(), BOTH);
    await french(() => view.result.current.error);
    expect(view.result.current.error).toBe('⟦No response received from fetch versions operation⟧');
    const requests = graphql.mock.calls.length;

    await toEnglish(view, () => view.result.current.error);
    expect(view.result.current.error).toBe('No response received from fetch versions operation');
    expect(graphql.mock.calls.length).toBe(requests);
  });

  it.each([
    ['listConfigurations', 'listConfigurationLibrary', ['*'], 'Failed to list configurations'],
    ['getFile', 'getConfigurationLibraryFile', ['p', 'c', 'f'], 'Failed to get file'],
  ] as const)('rewords the configuration library error of %s and reads nothing again', async (fn, op, args, english) => {
    graphql.mockResolvedValue({ data: { [op]: { success: false, error: null } } });
    const view = renderHookWithIntl(() => useConfigurationLibrary(), BOTH);
    await waitFor(async () => {
      await act(async () => {
        await (view.result.current[fn] as (...a: unknown[]) => Promise<unknown>)(...args);
      });
      expect(view.result.current.error).toBe(`⟦${english}⟧`);
    });
    const requests = graphql.mock.calls.length;

    await toEnglish(view, () => view.result.current.error);
    expect(view.result.current.error).toBe(english);
    expect(graphql.mock.calls.length).toBe(requests);
  });
});
