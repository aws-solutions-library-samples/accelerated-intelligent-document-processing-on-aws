// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The hooks whose own errors became UiError (issue #2267, PR 1). A hook that has no intl keeps
 * the UiError it raised, so the screen words it in the UI's language; a hook that has intl words
 * its error in French (Canada) under fr-CA. The English is the text the error always had.
 */
import React from 'react';
import { act, renderHook, waitFor } from '@testing-library/react';
import { createIntl, IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { onIntlError } from '../../i18n/LocaleProvider';
import { UiError } from '../utils/graphql-error';
import useExtensionTerraformConfiguration from '../use-extension-terraform-configuration';
import useFeatureLaunchUrl from '../use-feature-launch-url';
import useSampleDocuments from '../use-sample-documents';
import useStartExtensionTerraformRun from '../use-start-extension-terraform-run';
import useSubscribeFeature from '../use-subscribe-feature';
import useUnsubscribeFeature from '../use-unsubscribe-feature';
import usePlannedRun from '../../components/run-plan/use-planned-run';

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));
vi.mock('../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));

const FR: Record<string, string> = {
  'common.apiError.noPayload': '{operation} n’a renvoyé aucune charge utile',
  'common.apiError.noRun': 'Le serveur n’a renvoyé aucune exécution',
  'common.apiError.code.notLeaseHolder': 'Prise en charge détenue par une autre personne : {detail}',
  'documents.upload.samples.uploadFailed': 'Échec du téléversement du document exemple',
  'featurePage.noLaunchUrl': 'Le serveur n’a renvoyé aucune URL de lancement',
  'featurePage.noMarketplaceUrl': 'subscribeFeature n’a pas renvoyé de marketplaceUrl',
  'featurePage.terraform.noConfiguration': 'Le serveur n’a renvoyé aucune configuration Terraform',
};
const french = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: FR, onError: onIntlError });

const inFrench = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR} onError={onIntlError}>
    {children}
  </IntlProvider>
);
const inEnglish = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en" onError={onIntlError}>
    {children}
  </IntlProvider>
);

/** The error a hook keeps: a UiError with its English, worded in French by the screen's intl. */
const expectRaised = (error: unknown, english: string, frenchText: string) => {
  expect(error).toBeInstanceOf(UiError);
  expect((error as UiError).message).toBe(english);
  expect((error as UiError).wordedWith(french)).toBe(frenchText);
};

beforeEach(() => {
  graphql.mockReset().mockResolvedValue({ data: {} });
});

describe('the extension hooks keep the UiError they raise', () => {
  it('useFeatureLaunchUrl, when the server returns no launch URL', async () => {
    const hook = renderHook(() => useFeatureLaunchUrl());
    await act(async () => {
      await hook.result.current.fetch('demo').catch(() => undefined);
    });
    expectRaised(hook.result.current.error, 'No launch URL returned from the server', 'Le serveur n’a renvoyé aucune URL de lancement');
  });

  it('useSubscribeFeature, when the server returns no payload or no marketplace URL', async () => {
    const hook = renderHook(() => useSubscribeFeature());
    await act(async () => {
      await hook.result.current.subscribe('demo').catch(() => undefined);
    });
    expectRaised(hook.result.current.error, 'subscribeFeature returned no payload', 'subscribeFeature n’a renvoyé aucune charge utile');

    graphql.mockResolvedValue({ data: { subscribeFeature: { featureId: 'demo', marketplaceUrl: null } } });
    await act(async () => {
      await hook.result.current.subscribe('demo').catch(() => undefined);
    });
    expectRaised(
      hook.result.current.error,
      'subscribeFeature did not return a marketplaceUrl — server cannot build a redirect target',
      'subscribeFeature n’a pas renvoyé de marketplaceUrl',
    );
  });

  it('useUnsubscribeFeature, when the server returns no payload', async () => {
    const hook = renderHook(() => useUnsubscribeFeature());
    await act(async () => {
      await hook.result.current.unsubscribe('demo').catch(() => undefined);
    });
    expectRaised(hook.result.current.error, 'unsubscribeFeature returned no payload', 'unsubscribeFeature n’a renvoyé aucune charge utile');
  });

  it('useExtensionTerraformConfiguration, when the server returns no configuration', async () => {
    const hook = renderHook(() => useExtensionTerraformConfiguration('demo', 'install'));
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    expectRaised(
      hook.result.current.error,
      'No Terraform configuration returned from the server',
      'Le serveur n’a renvoyé aucune configuration Terraform',
    );
  });

  it('useStartExtensionTerraformRun, when the server returns no run', async () => {
    const hook = renderHook(() => useStartExtensionTerraformRun());
    await act(async () => {
      await hook.result.current.start('demo', 'install').catch(() => undefined);
    });
    expectRaised(hook.result.current.error, 'No run returned from the server', 'Le serveur n’a renvoyé aucune exécution');
  });

  it('keeps a server error as the server sent it', async () => {
    graphql.mockRejectedValue({ errors: [{ message: 'Not Authorized to access getFeatureLaunchUrl' }] });
    const hook = renderHook(() => useFeatureLaunchUrl());
    await act(async () => {
      await hook.result.current.fetch('demo').catch(() => undefined);
    });
    expect(hook.result.current.error).not.toBeInstanceOf(UiError);
    expect(hook.result.current.error?.message).toBe('Not Authorized to access getFeatureLaunchUrl');
  });
});

describe('useSampleDocuments words its own error', () => {
  it('in French (Canada) under fr-CA', async () => {
    graphql.mockResolvedValue({ data: { uploadSampleDocument: { success: false, error: null } } });
    const hook = renderHook(() => useSampleDocuments(), { wrapper: inFrench });
    let result: Awaited<ReturnType<typeof hook.result.current.uploadSample>> | undefined;
    await act(async () => {
      result = await hook.result.current.uploadSample('sample-1', '');
    });
    expect(result).toEqual({ success: false, objectKeys: [], error: 'Échec du téléversement du document exemple' });
  });

  it('words a coded server refusal in French (Canada) under fr-CA', async () => {
    graphql.mockRejectedValue({ errors: [{ message: 'NOT_FOUND: no sample sample-1' }] });
    const hook = renderHook(() => useSampleDocuments(), {
      wrapper: ({ children }: { children: React.ReactNode }) => (
        <IntlProvider
          locale="fr-CA"
          defaultLocale="en"
          messages={{ 'common.apiError.code.notFound': 'Introuvable : {detail}' }}
          onError={onIntlError}
        >
          {children}
        </IntlProvider>
      ),
    });
    let result: Awaited<ReturnType<typeof hook.result.current.uploadSample>> | undefined;
    await act(async () => {
      result = await hook.result.current.uploadSample('sample-1', '');
    });
    expect(result?.error).toBe('Introuvable : no sample sample-1');
  });

  it('as before under en, and shows the server’s reason as sent', async () => {
    graphql.mockResolvedValue({ data: { uploadSampleDocument: { success: false, error: null } } });
    const hook = renderHook(() => useSampleDocuments(), { wrapper: inEnglish });
    let result: Awaited<ReturnType<typeof hook.result.current.uploadSample>> | undefined;
    await act(async () => {
      result = await hook.result.current.uploadSample('sample-1', '');
    });
    expect(result?.error).toBe('Failed to upload sample document');

    graphql.mockResolvedValue({ data: { uploadSampleDocument: { success: false, error: 'Sample not found' } } });
    await act(async () => {
      result = await hook.result.current.uploadSample('sample-1', '');
    });
    expect(result?.error).toBe('Sample not found');
  });
});

describe('usePlannedRun words a failed read in the UI language', () => {
  it('a UiError and a coded server line in French (Canada) under fr-CA', async () => {
    const load = vi
      .fn()
      .mockRejectedValueOnce(new UiError({ id: 'common.apiError.noRun', defaultMessage: 'No run returned from the server' }));
    const hook = renderHook(() => usePlannedRun(load, true), { wrapper: inFrench });
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    expect(hook.result.current.error).toBe('Le serveur n’a renvoyé aucune exécution');

    load.mockRejectedValueOnce({ errors: [{ message: 'NOT_LEASE_HOLDER: this item is assigned to someone else' }] });
    act(() => hook.result.current.retry());
    await waitFor(() =>
      expect(hook.result.current.error).toBe('Prise en charge détenue par une autre personne : this item is assigned to someone else'),
    );
  });

  it('the server’s text as sent under en', async () => {
    const load = vi.fn().mockRejectedValue({ errors: [{ message: 'NOT_LEASE_HOLDER: this item is assigned to someone else' }] });
    const hook = renderHook(() => usePlannedRun(load, true), { wrapper: inEnglish });
    await waitFor(() => expect(hook.result.current.loading).toBe(false));
    expect(hook.result.current.error).toBe('NOT_LEASE_HOLDER: this item is assigned to someone else');
  });
});
