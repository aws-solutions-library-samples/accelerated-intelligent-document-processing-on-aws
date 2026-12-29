// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The reason the Policy Discovery form gives when it cannot read the chosen profile: the
 * catalog's text under fr-CA, English with no provider, and the server's own reason as it is.
 */

import { renderHook, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { createIntl, useIntl } from 'react-intl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHookWithIntl } from '../../test-utils/renderWithIntl';
import { markedCatalog } from '../../test-utils/markedCatalog';
import { formatSaid } from '../../components/discovery/localizedText';

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../graphql/generated', () => ({ getConfigVersion: 'getConfigVersion' }));

import usePolicyGroupChange from '../use-policy-group-change';

const OPTIONS = { enabled: true, version: 'staging', policyGroup: 'NCCI Manual' };

beforeEach(() => {
  graphql.mockReset();
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('usePolicyGroupChange load error', () => {
  it('says what to say, and is worded in the language shown, with no second request on a switch', async () => {
    graphql.mockResolvedValue({ data: { getConfigVersion: { success: false } } });
    const view = renderHookWithIntl(
      () => {
        const intl = useIntl();
        const { loadError } = usePolicyGroupChange(OPTIONS);
        return { text: loadError === null ? null : formatSaid(intl, loadError) };
      },
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() },
    );
    await waitFor(() => expect(view.result.current.text).toBe('⟦the profile could not be read⟧'));
    expect(graphql).toHaveBeenCalledTimes(1);
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.text).toBe('the profile could not be read'));
    expect(graphql).toHaveBeenCalledTimes(1);
  });

  it('is English with no provider', async () => {
    graphql.mockResolvedValue({ data: { getConfigVersion: { success: false } } });
    const { result } = renderHook(() => usePolicyGroupChange(OPTIONS));
    await waitFor(() => expect(result.current.loadError).not.toBeNull());
    expect(formatSaid(createIntl({ locale: 'en', defaultLocale: 'en' }), result.current.loadError!)).toBe('the profile could not be read');
  });

  it("is the server's own reason, as it is, when it gives one", async () => {
    graphql.mockResolvedValue({ data: { getConfigVersion: { success: false, error: { message: 'Access denied' } } } });
    const { result } = renderHook(() => usePolicyGroupChange(OPTIONS));
    await waitFor(() => expect(result.current.loadError).toBe('Access denied'));
  });

  it("words the server's code in its reason in the language shown, and keeps the message of an Amplify { errors } rejection as sent", async () => {
    graphql.mockResolvedValue({ data: { getConfigVersion: { success: false, error: { message: 'STALE_EDIT: read detail' } } } });
    const view = renderHookWithIntl(
      () => {
        const intl = useIntl();
        const { loadError } = usePolicyGroupChange(OPTIONS);
        return { text: loadError === null ? null : formatSaid(intl, loadError) };
      },
      {
        locale: 'fr-CA',
        enabledLocales: ['en', 'fr-CA'],
        messages: { ...markedCatalog(), 'common.apiError.code.staleEdit': 'Modification périmée : {detail}' },
      },
    );
    await waitFor(() => expect(view.result.current.text).toBe('Modification périmée : read detail'));
    view.setLocale('en');
    await waitFor(() => expect(view.result.current.text).toBe('STALE_EDIT: read detail'));
    expect(graphql).toHaveBeenCalledTimes(1);

    graphql.mockReset();
    graphql.mockRejectedValue({ errors: [{ message: 'denied by the API' }] });
    const { result } = renderHook(() => usePolicyGroupChange(OPTIONS));
    await waitFor(() => expect(result.current.loadError).toBe('denied by the API'));
  });
});
