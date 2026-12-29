// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The server's text in the configuration hooks' errors is worded through `describeServerText` at read: a
 * backend code (`CODE: detail`) and the generic server error read in French, an Amplify `{ errors }`
 * rejection shows its message, and a language switch rewords the text without a request.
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

const BOTH = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;
const CODED = 'BAD_ARGUMENT: the name is empty';
const SERVER_ERROR = 'An unexpected server error occurred. Request ID: 1b9d6bcd';

beforeEach(() => {
  graphql.mockReset();
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const french = (read: () => string | null) => waitFor(() => expect(read()).toContain('⟦'));

describe('the configuration hooks word the server text', () => {
  it('useConfiguration: a load refusal with a code, then a switch to English as sent', async () => {
    graphql.mockResolvedValue({ data: { getConfigVersion: { success: false, error: { message: CODED } } } });
    const view = renderHookWithIntl(() => useConfiguration('lending'), BOTH);
    await french(() => view.result.current.error);
    expect(view.result.current.error).not.toContain(CODED);
    expect(view.result.current.error).toContain('the name is empty');
    const requests = graphql.mock.calls.length;

    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).not.toContain('⟦'));
    expect(view.result.current.error).toBe(`Failed to load configuration: ${CODED}`);
    expect(graphql.mock.calls.length).toBe(requests);
  });

  it('useConfiguration: an Amplify { errors } rejection on load shows its message, the generic error in French', async () => {
    graphql.mockRejectedValue({ errors: [{ message: SERVER_ERROR }, {}] });
    const view = renderHookWithIntl(() => useConfiguration('lending'), BOTH);
    await french(() => view.result.current.error);
    expect(view.result.current.error).not.toContain(SERVER_ERROR);
    expect(view.result.current.error).toContain('1b9d6bcd');
    expect(view.result.current.error).toContain('⟦Unknown GraphQL error⟧');
  });

  it('useConfiguration: a save refusal with a code reaches onError in French', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      String(query).includes('updateConfiguration')
        ? { data: { updateConfiguration: { success: false, error: { message: CODED } } } }
        : { data: { getConfigVersion: { success: true, Schema: '{"type":"object"}', Default: '{}', Custom: '{}' } } },
    );
    const view = renderHookWithIntl(() => useConfiguration(null), BOTH);
    let reported = '';
    await vi.waitFor(async () => {
      await act(async () => {
        await view.result.current.updateConfiguration('lending', {}, undefined, { onError: (m) => (reported = m) });
      });
      expect(reported).toContain('⟦');
    });
    expect(reported).not.toContain(CODED);
    expect(reported).toContain('the name is empty');
  });

  it('useConfigurationVersions: a list refusal with a code, reworded by a switch without a request', async () => {
    graphql.mockResolvedValue({ data: { getConfigVersions: { success: false, error: { message: CODED } } } });
    const view = renderHookWithIntl(() => useConfigurationVersions(), BOTH);
    await french(() => view.result.current.error);
    expect(view.result.current.error).not.toContain(CODED);
    const requests = graphql.mock.calls.length;

    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe(CODED));
    expect(graphql.mock.calls.length).toBe(requests);
  });

  it('useConfigurationLibrary: an Amplify { errors } rejection shows its message, with its code in French', async () => {
    graphql.mockRejectedValue({ errors: [{ message: CODED }] });
    const view = renderHookWithIntl(() => useConfigurationLibrary(), BOTH);
    await waitFor(async () => {
      await act(async () => {
        await view.result.current.listConfigurations('*');
      });
      expect(view.result.current.error).toContain('⟦');
    });
    expect(view.result.current.error).not.toContain('[object Object]');
    expect(view.result.current.error).toContain('the name is empty');
  });

  it('useConfigProfileRevisions: a refusal with a code reads in French and is as sent in English', async () => {
    graphql.mockResolvedValue({ data: { restoreConfigProfileRevision: { success: false, error: { message: CODED } } } });
    const view = renderHookWithIntl(() => useConfigProfileRevisions(), BOTH);
    await act(async () => {
      await view.result.current.restoreRevision('p', 3);
    });
    await french(() => view.result.current.error);
    expect(view.result.current.error).not.toContain(CODED);

    view.setLocale('en');
    await waitFor(() => expect(view.result.current.error).toBe(CODED));
  });
});
