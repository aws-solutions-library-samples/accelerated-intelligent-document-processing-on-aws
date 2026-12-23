// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The optional document attributes field on the Upload panel (#1851).
 *
 * The field's text is sent as the `uploadDocument` `attributes` argument, which is
 * where the server validates it and signs it into the POST. Pinned here: the text
 * reaches the API call, an empty field sends nothing (so an upload without
 * attributes is the request it always was), and text that is not a JSON object is
 * refused before any API call is made.
 */

import React from 'react';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';

const api = vi.hoisted(() => ({ graphql: vi.fn() }));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: api.graphql }),
}));

vi.mock('../../../contexts/settings', () => ({
  default: () => ({ settings: { InputBucket: 'input-bucket' } }),
}));

const versions = [{ versionName: 'default', isActive: true }];
const versionOptions = [{ label: 'default (Active)', value: 'default' }];
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({ versions, getVersionOptions: () => versionOptions, saveAsNewVersion: vi.fn() }),
}));
vi.mock('../../../hooks/use-sample-documents', () => ({
  default: () => ({ listSamples: vi.fn(async () => []), uploadSample: vi.fn() }),
}));
vi.mock('../../../hooks/use-configuration-library', () => ({
  default: () => ({ getFile: vi.fn() }),
}));
vi.mock('../../common/ConfigRevisionSelector', () => ({
  default: () => null,
}));
vi.mock('../../../hooks/use-config-prefix-mappings', () => ({
  default: () => ({ previewAssignment: vi.fn(async () => null) }),
}));

import UploadDocumentPanel from '../UploadDocumentPanel';
import { attributesArgument } from '../attributes-argument';

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const fill = (container: HTMLElement, attributes: string) => {
  const file = new File(['%PDF'], 'statement.pdf', { type: 'application/pdf' });
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files: [file] } });
  const textarea = screen.getByLabelText('Document attributes (optional)') as HTMLTextAreaElement;
  fireEvent.change(textarea, { target: { value: attributes } });
};

const upload = () => fireEvent.click(screen.getByRole('button', { name: /upload/i }));

describe('UploadDocumentPanel document attributes', () => {
  beforeEach(() => {
    api.graphql.mockReset();
    api.graphql.mockResolvedValue({
      data: {
        uploadDocument: {
          presignedUrl: JSON.stringify({ url: 'https://s3.example', fields: {} }),
          objectKey: 'statement.pdf',
          usePostMethod: 'true',
        },
      },
    });
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: true, status: 204 })),
    );
  });
  afterEach(() => vi.unstubAllGlobals());

  it('sends the attributes text with the upload request', async () => {
    const { container } = render(<UploadDocumentPanel />, { wrapper: English });
    fill(container, ' {"account_id": "ACME-0042"} ');
    upload();

    await waitFor(() => expect(api.graphql).toHaveBeenCalled());
    expect(api.graphql.mock.calls[0][0].variables.attributes).toBe('{"account_id": "ACME-0042"}');
  });

  it('sends no attributes when the field is empty', async () => {
    const { container } = render(<UploadDocumentPanel />, { wrapper: English });
    fill(container, '   ');
    upload();

    await waitFor(() => expect(api.graphql).toHaveBeenCalled());
    expect(api.graphql.mock.calls[0][0].variables.attributes).toBeUndefined();
  });

  it.each(['not json', '["a"]', 'null', '"text"'])('refuses %s before calling the API', async (text) => {
    const { container } = render(<UploadDocumentPanel />, { wrapper: English });
    fill(container, text);
    upload();

    expect(await screen.findByText(/Document attributes must be a JSON object/)).toBeTruthy();
    expect(api.graphql).not.toHaveBeenCalled();
  });
});

describe('attributesArgument', () => {
  it('reads an object, nothing, or a refusal', () => {
    expect(attributesArgument('{"a": 1}')).toBe('{"a": 1}');
    expect(attributesArgument('')).toBeUndefined();
    expect(attributesArgument('[1]')).toBeNull();
    expect(attributesArgument('{')).toBeNull();
  });
});
