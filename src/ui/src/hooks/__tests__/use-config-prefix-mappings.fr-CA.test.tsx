// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The prefix-mapping hook's own error texts follow the language. A failure with no server
 * message keeps what failed, not a sentence, and the sentence is made while rendering: it
 * reads French under `fr-CA` and English again after a switch. A server message stays as
 * the server sent it.
 */
import { act, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { renderHookWithIntl } from '../../test-utils/renderWithIntl';

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));

vi.mock('virtual:i18n-catalogs', () => import('../../test-utils/i18nCatalogsMock'));
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql }) }));
vi.mock('../../graphql/generated', () => ({
  listConfigPrefixMappings: 'listConfigPrefixMappings',
  listConfigPrefixMappingHistory: 'listConfigPrefixMappingHistory',
  putConfigPrefixMapping: 'putConfigPrefixMapping',
  deleteConfigPrefixMapping: 'deleteConfigPrefixMapping',
  resolveConfigPrefixMapping: 'resolveConfigPrefixMapping',
}));

import useConfigPrefixMappings from '../use-config-prefix-mappings';

// Fixture French, so the assertions can tell the catalog from the English default.
const FR = {
  'configPrefixMappings.hook.loadFailed': 'Échec du chargement des mappages de préfixes',
  'configPrefixMappings.hook.saveFailed': 'Échec de l’enregistrement du mappage',
  'configPrefixMappings.hook.deleteFailed': 'Échec de la suppression du mappage',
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

describe('useConfigPrefixMappings errors under fr-CA', () => {
  it('words a failed load in French, then in English after a switch to en', async () => {
    graphql.mockRejectedValue(new Error('network'));
    const view = renderHookWithIntl(() => useConfigPrefixMappings(), FR_CA);
    await act(async () => {
      await view.result.current.loadMappings();
    });
    await waitFor(() => expect(view.result.current.error).toBe('Échec du chargement des mappages de préfixes'));

    view.setLocale('en');
    expect(view.result.current.error).toBe('Failed to load configuration prefix mappings');
  });

  it('words a failed save and a refused delete with no server message in French', async () => {
    graphql.mockRejectedValueOnce(new Error('network'));
    const { result } = renderHookWithIntl(() => useConfigPrefixMappings(), FR_CA);
    await act(async () => {
      await result.current.saveMapping({ prefix: 'acme/', configProfile: 'lending' });
    });
    await waitFor(() => expect(result.current.error).toBe('Échec de l’enregistrement du mappage'));

    graphql.mockResolvedValueOnce({ data: { deleteConfigPrefixMapping: { success: false, error: { type: 'Error', message: '' } } } });
    await act(async () => {
      await result.current.removeMapping('acme/');
    });
    expect(result.current.error).toBe('Échec de la suppression du mappage');
  });

  it('keeps a server refusal as the server sent it', async () => {
    const refusal = "A mapping prefix must not start with '/'.";
    graphql.mockResolvedValue({
      data: { putConfigPrefixMapping: { success: false, error: { type: 'ValidationError', message: refusal } } },
    });
    const { result } = renderHookWithIntl(() => useConfigPrefixMappings(), FR_CA);
    await act(async () => {
      await result.current.saveMapping({ prefix: '/acme/', configProfile: 'lending' });
    });
    expect(result.current.error).toBe(refusal);
  });

  it("words the server's generic error text in French, and keeps it as sent in English", async () => {
    const text = 'An unexpected server error occurred. Request ID: r-1';
    graphql.mockResolvedValue({ data: { putConfigPrefixMapping: { success: false, error: { type: 'Error', message: text } } } });
    const view = renderHookWithIntl(() => useConfigPrefixMappings(), FR_CA);
    await act(async () => {
      await view.result.current.saveMapping({ prefix: 'acme/', configProfile: 'lending' });
    });
    expect(view.result.current.error).toBe('Une erreur serveur inattendue s’est produite. ID de requête : r-1');
    view.setLocale('en');
    expect(view.result.current.error).toBe(text);
  });
});
