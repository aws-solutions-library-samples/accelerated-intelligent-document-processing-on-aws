// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Set Generator hook keeps a failed request's reason as data
 * (`GenerationRequestError`), and `generationErrorText` words it in the screen's language:
 * from the catalog for the UI's own reasons (no extension, no token, a bare status, no job
 * id), as the generator sent it for the generator's own text.
 */

import type { MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import { act, renderHook } from '@testing-library/react';
import { createIntl } from 'react-intl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog } from '../../test-utils/markedCatalog';

const feature = vi.hoisted(() => ({ endpoint: 'https://gen.example/' as string | null, token: 'jwt' as string | null }));
vi.mock('../use-installed-features', () => ({
  default: () => ({
    loading: false,
    byId: () => (feature.endpoint ? { featureId: 'idp-data-generator', featureApiEndpoint: feature.endpoint } : undefined),
  }),
}));
vi.mock('../../api/auth-session', () => ({
  fetchSharedAuthSession: async () => ({ tokens: feature.token ? { idToken: { toString: () => feature.token } } : undefined }),
}));

import useSyntheticDataGenerator, { GenerationRequestError, generationErrorText } from '../use-synthetic-data-generator';

const french = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: markedCatalog() as Record<string, MessageFormatElement[]> });
const english = createIntl({ locale: 'en', defaultLocale: 'en', messages: {} });

const reply = (status: number, body: unknown) => vi.fn(async () => ({ ok: status < 400, status, json: async () => body }));

/** What generateFromPrompt rejects with. */
const failure = async (): Promise<unknown> => {
  const { result } = renderHook(() => useSyntheticDataGenerator());
  let caught: unknown;
  await act(async () => {
    await result.current.generateFromPrompt({ prompt: 'Payslips', count: 2 }).catch((err: unknown) => {
      caught = err;
    });
  });
  return caught;
};

beforeEach(() => {
  feature.endpoint = 'https://gen.example/';
  feature.token = 'jwt';
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('the Test Set Generator request errors', () => {
  it('words a refusal with no reason from the catalog, with its status', async () => {
    vi.stubGlobal('fetch', reply(500, {}));
    const err = await failure();
    expect(err).toBeInstanceOf(GenerationRequestError);
    expect(generationErrorText(french, err)).toBe('⟦Generation request failed (⟧500⟦)⟧');
    expect(generationErrorText(english, err)).toBe('Generation request failed (500)');
  });

  it('words a reply with no job id from the catalog', async () => {
    vi.stubGlobal('fetch', reply(200, {}));
    const err = await failure();
    expect(generationErrorText(french, err)).toBe('⟦Generation request did not return a job id⟧');
    expect(generationErrorText(english, err)).toBe('Generation request did not return a job id');
  });

  it('words a missing extension from the catalog, and keeps the missing-token error as thrown', async () => {
    vi.stubGlobal('fetch', reply(200, { jobId: 'job-1' }));
    // Thrown outside React by _authToken, so it stays English until it moves to UiError.
    feature.token = null;
    const noToken = await failure();
    expect(generationErrorText(french, noToken)).toBe('No Cognito idToken available');

    feature.token = 'jwt';
    feature.endpoint = null;
    const notInstalled = await failure();
    expect(generationErrorText(french, notInstalled)).toBe('⟦The Test Set Generator extension is not installed⟧');
    expect(generationErrorText(english, notInstalled)).toBe('The Test Set Generator extension is not installed');
  });

  it('shows the generator’s own reason as it came', async () => {
    vi.stubGlobal('fetch', reply(400, { error: 'Quota exceeded' }));
    const err = await failure();
    expect(err).not.toBeInstanceOf(GenerationRequestError);
    expect(generationErrorText(french, err)).toBe('Quota exceeded');
  });

  it('still starts a job', async () => {
    vi.stubGlobal('fetch', reply(200, { jobId: 'job-1' }));
    const { result } = renderHook(() => useSyntheticDataGenerator());
    let jobId = '';
    await act(async () => {
      jobId = await result.current.generateFromPrompt({ prompt: 'Payslips', count: 2 });
    });
    expect(jobId).toBe('job-1');
  });
});
