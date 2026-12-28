// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React from 'react';
import { IntlProvider } from 'react-intl';
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { onIntlError } from '../../../i18n/LocaleProvider';
import useQuickStartUpload, { type QuickStartUploadOutcome } from '../useQuickStartUpload';

const { graphqlMock } = vi.hoisted(() => ({ graphqlMock: vi.fn() }));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: graphqlMock }),
}));
vi.mock('../../../contexts/settings', () => ({
  default: () => ({ settings: { DiscoveryBucket: 'discovery-bucket' } }),
}));

const ZIP_PUT_URL = 'https://discovery-bucket.s3.us-east-1.amazonaws.com/multi-doc-discovery/quick-start.zip?X-Amz-Signature=abc123';
const ZIP_KEY = 'multi-doc-discovery/quick-start.zip';
const SINGLE_POST = { url: 'https://discovery-bucket.s3.us-east-1.amazonaws.com/', fields: { key: 'discovery/paystub.pdf', policy: 'p' } };
const SINGLE_KEY = 'discovery/paystub.pdf';

const operation = (args: { query: string }) => /(?:mutation|query)\s+(\w+)/.exec(args.query)?.[1];

const answer = (args: { query: string }) => {
  switch (operation(args)) {
    case 'UploadMultiDocDiscoveryZip':
      return { data: { uploadMultiDocDiscoveryZip: { presignedUrl: ZIP_PUT_URL, objectKey: ZIP_KEY } } };
    case 'StartMultiDocDiscovery':
      return { data: { startMultiDocDiscovery: { jobId: 'job-1', status: 'QUEUED' } } };
    case 'UploadDiscoveryDocument':
      return {
        data: { uploadDiscoveryDocument: { presignedUrl: JSON.stringify(SINGLE_POST), objectKey: SINGLE_KEY, usePostMethod: 'true' } },
      };
    case 'ListDiscoveryJobs':
      return { data: { listDiscoveryJobs: { DiscoveryJobs: [] } } };
    default:
      throw new Error(`unexpected operation ${operation(args)}`);
  }
};

const pdf = (name: string) => new File([new Uint8Array([37, 80, 68, 70])], name, { type: 'application/pdf' });
const zip = (name: string) => new File([new Uint8Array([80, 75, 3, 4])], name, { type: 'application/zip' });

const calledOperations = () => graphqlMock.mock.calls.map(([args]) => operation(args as { query: string }));
const variablesOf = (name: string) => graphqlMock.mock.calls.find(([args]) => operation(args as { query: string }) === name)?.[0].variables;

describe('useQuickStartUpload', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    graphqlMock.mockReset();
    graphqlMock.mockImplementation(async (args: { query: string }) => answer(args));
    fetchMock = vi.fn().mockResolvedValue({ ok: true, statusText: 'OK' });
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const upload = async (files: File[]) => {
    const onError = vi.fn();
    const hook = renderHook(() => useQuickStartUpload({ onError }), {
      wrapper: ({ children }) => React.createElement(IntlProvider, { locale: 'en', defaultLocale: 'en' }, children),
    });
    await act(async () => {
      await hook.result.current.startUpload(files, 'quickstart');
    });
    hook.unmount();
    return onError;
  };

  it('PUTs several attached documents as one zip and starts discovery on its key', async () => {
    const onError = await upload([pdf('paystub-1.pdf'), pdf('paystub-2.pdf')]);

    expect(onError).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(ZIP_PUT_URL);
    expect(init).toMatchObject({ method: 'PUT', headers: { 'Content-Type': 'application/zip' } });
    expect(init.body).toBeInstanceOf(File);
    expect(variablesOf('StartMultiDocDiscovery')).toMatchObject({ configVersion: 'quickstart', s3Prefix: ZIP_KEY });
  });

  it('PUTs an attached zip as it is', async () => {
    const attached = zip('examples.zip');
    const onError = await upload([attached]);

    expect(onError).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledWith(ZIP_PUT_URL, expect.objectContaining({ method: 'PUT', body: attached }));
    expect(calledOperations()).toContain('StartMultiDocDiscovery');
  });

  it('posts one attached document to its presigned form, as single-document discovery', async () => {
    const onError = await upload([pdf('paystub.pdf')]);

    expect(onError).not.toHaveBeenCalled();
    expect(calledOperations()).not.toContain('UploadMultiDocDiscoveryZip');
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe(SINGLE_POST.url);
    expect(init.method).toBe('POST');
    expect(init.body).toBeInstanceOf(FormData);
    expect((init.body as FormData).get('key')).toBe(SINGLE_KEY);
  });

  it('names the status when a single-document upload is refused with no status text', async () => {
    fetchMock.mockResolvedValue({ ok: false, status: 403, statusText: '' });
    const onError = await upload([pdf('paystub.pdf')]);
    expect(onError).toHaveBeenCalledWith('Upload failed: HTTP 403');
  });

  it('shows its own error in the UI language and keeps the English for the agent', async () => {
    fetchMock.mockResolvedValue({ ok: false, status: 403, statusText: 'Forbidden' });
    const onError = vi.fn();
    const hook = renderHook(() => useQuickStartUpload({ onError }), {
      wrapper: ({ children }) =>
        React.createElement(
          IntlProvider,
          {
            locale: 'fr-CA',
            defaultLocale: 'en',
            onError: onIntlError,
            messages: { 'agentChat.quickStartUpload.uploadHttpError': 'Échec du téléversement : HTTP {status} {statusText}' },
          },
          children,
        ),
    });
    let outcome: QuickStartUploadOutcome | undefined;
    await act(async () => {
      outcome = await hook.result.current.startUpload([pdf('paystub.pdf')], 'quickstart');
    });
    hook.unmount();

    expect(onError).toHaveBeenCalledWith('Échec du téléversement : HTTP 403 Forbidden');
    // The note the Quick Start agent reads keeps the English.
    expect(outcome).toMatchObject({
      started: false,
      message: 'Échec du téléversement : HTTP 403 Forbidden',
      reason: 'Upload failed: HTTP 403 Forbidden',
    });
  });
});

describe('a refused discovery start', () => {
  const HOOK_ONLY_REFUSAL =
    "Multi-document discovery did not run: the configuration profile 'quickstart' follows 'default', which is hook-only.";

  beforeEach(() => {
    graphqlMock.mockReset();
    graphqlMock.mockImplementation(async (args: { query: string }) => answer(args));
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, statusText: 'OK' }));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  // The REST client rejects with the dispatcher's body, not with an Error.
  const refuseStartWith = (refusal: { message: string; errorType: string }) => {
    graphqlMock.mockReset();
    graphqlMock.mockImplementation(async (args: { query: string }) => {
      if (operation(args) === 'StartMultiDocDiscovery') throw { errors: [refusal] };
      return answer(args);
    });
  };

  const start = async (files: File[]) => {
    const onError = vi.fn();
    const hook = renderHook(() => useQuickStartUpload({ onError }), {
      wrapper: ({ children }) => React.createElement(IntlProvider, { locale: 'en', defaultLocale: 'en' }, children),
    });
    let outcome: unknown;
    await act(async () => {
      outcome = await hook.result.current.startUpload(files, 'quickstart');
    });
    hook.unmount();
    return { onError, outcome };
  };

  it("shows the resolver's reason rather than a bare 'Upload failed'", async () => {
    refuseStartWith({ message: HOOK_ONLY_REFUSAL, errorType: 'ValueError' });
    const { onError, outcome } = await start([pdf('a.pdf'), pdf('b.pdf')]);

    expect(onError).toHaveBeenCalledWith(HOOK_ONLY_REFUSAL);
    expect(outcome).toEqual({ started: false, message: HOOK_ONLY_REFUSAL, reason: HOOK_ONLY_REFUSAL, retryable: false });
  });

  it('treats an unconfirmed policy as a moment to try again', async () => {
    refuseStartWith({
      message: 'Multi-document discovery did not run: could not confirm the model-routing policy; retry.',
      errorType: 'HookOnlyPolicyUnconfirmed',
    });
    const { onError, outcome } = await start([zip('examples.zip')]);

    expect(onError).toHaveBeenCalledWith(expect.stringContaining('Try again in a moment'));
    expect(outcome).toMatchObject({ started: false, retryable: true });
  });

  it('reports a started discovery as started', async () => {
    const { onError, outcome } = await start([pdf('a.pdf'), pdf('b.pdf')]);

    expect(onError).not.toHaveBeenCalled();
    expect(outcome).toEqual({ started: true });
  });

  it('words the code before the reason in the UI language, and keeps the English for the agent', async () => {
    refuseStartWith({ message: 'BAD_CONFIGURATION: the profile has no classes yet', errorType: 'BadRequest' });
    const onError = vi.fn();
    const hook = renderHook(() => useQuickStartUpload({ onError }), {
      wrapper: ({ children }) =>
        React.createElement(
          IntlProvider,
          {
            locale: 'fr-CA',
            defaultLocale: 'en',
            onError: onIntlError,
            messages: { 'common.apiError.code.badConfiguration': 'Configuration incorrecte : {detail}' },
          },
          children,
        ),
    });
    let outcome: QuickStartUploadOutcome | undefined;
    await act(async () => {
      outcome = await hook.result.current.startUpload([pdf('a.pdf'), pdf('b.pdf')], 'quickstart');
    });
    hook.unmount();

    expect(onError).toHaveBeenCalledWith('Configuration incorrecte : the profile has no classes yet');
    expect(outcome).toMatchObject({
      message: 'Configuration incorrecte : the profile has no classes yet',
      reason: 'BAD_CONFIGURATION: the profile has no classes yet',
    });
  });
});
