// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The tenant hook's own error texts follow the language. A failure with no server message
 * keeps what failed, not a sentence, and the sentence is made while rendering: it reads
 * French under `fr-CA` and English again after a switch, which a sentence stored in state
 * by a callback made at mount could not do. A server message stays as the server sent it.
 */
import { act, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { renderHookWithIntl } from '../../test-utils/renderWithIntl';

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../graphql/generated', () => ({ listTenants: 'listTenants', putTenant: 'putTenant', deleteTenant: 'deleteTenant' }));

import useTenants from '../use-tenants';

// Fixture French, so the assertions can tell the catalog from the English default.
const FR = {
  'tenants.hook.loadFailed': 'Échec du chargement des locataires',
  'tenants.hook.saveFailed': 'Échec de l’enregistrement du locataire',
  'tenants.hook.deleteFailed': 'Échec de la suppression du locataire',
  'common.apiError.internal': 'Une erreur serveur inattendue s’est produite. ID de requête : {requestId}',
};
const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR } as const;

beforeEach(() => {
  graphql.mockReset();
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('useTenants errors under fr-CA', () => {
  it('words a failed load in French, then in English after a switch to en', async () => {
    graphql.mockRejectedValue(new Error('network'));
    const view = renderHookWithIntl(() => useTenants(), FR_CA);
    await act(async () => {
      await view.result.current.loadTenants();
    });
    await waitFor(() => expect(view.result.current.error).toBe('Échec du chargement des locataires'));

    view.setLocale('en');
    expect(view.result.current.error).toBe('Failed to load tenants');
  });

  it('words a refused save and a refused delete with no server message in French', async () => {
    graphql.mockResolvedValue({ data: { putTenant: { success: false, error: null }, deleteTenant: { success: false, error: null } } });
    const { result } = renderHookWithIntl(() => useTenants(), FR_CA);
    await act(async () => {
      await result.current.saveTenant({ tenantId: 'acme', prefixes: ['clients/acme/'], profilePattern: 'acme-*' });
    });
    await waitFor(() => expect(result.current.error).toBe('Échec de l’enregistrement du locataire'));
    await act(async () => {
      await result.current.removeTenant('acme');
    });
    expect(result.current.error).toBe('Échec de la suppression du locataire');
  });

  it('keeps a server refusal as the server sent it', async () => {
    const refusal = "Prefix 'clients/acme/' overlaps tenant 'globex'";
    graphql.mockResolvedValue({ data: { putTenant: { success: false, error: { type: 'ValidationError', message: refusal } } } });
    const { result } = renderHookWithIntl(() => useTenants(), FR_CA);
    await act(async () => {
      await result.current.saveTenant({ tenantId: 'acme', prefixes: ['clients/acme/'], profilePattern: 'acme-*' });
    });
    expect(result.current.error).toBe(refusal);
  });

  it('returns a string a caller set through setError unchanged, and clears it', async () => {
    const { result } = renderHookWithIntl(() => useTenants(), FR_CA);
    act(() => result.current.setError('Set by the caller'));
    expect(result.current.error).toBe('Set by the caller');
    act(() => result.current.setError(null));
    expect(result.current.error).toBeNull();
  });

  it("words the server's generic error text in French, and keeps it as sent in English", async () => {
    const text = 'An unexpected server error occurred. Request ID: r-1';
    graphql.mockResolvedValue({ data: { putTenant: { success: false, error: { type: 'Error', message: text } } } });
    const view = renderHookWithIntl(() => useTenants(), FR_CA);
    await act(async () => {
      await view.result.current.saveTenant({ tenantId: 'acme', prefixes: ['clients/acme/'], profilePattern: 'acme-*' });
    });
    expect(view.result.current.error).toBe('Une erreur serveur inattendue s’est produite. ID de requête : r-1');
    view.setLocale('en');
    expect(view.result.current.error).toBe(text);
  });
});
