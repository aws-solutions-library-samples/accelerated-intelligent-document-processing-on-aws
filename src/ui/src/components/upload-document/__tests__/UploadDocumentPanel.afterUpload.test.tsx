// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * What the Upload panel leaves behind after an upload (#3062).
 *
 * The uploaded files stayed selected, so a second click on Upload uploaded them again
 * as duplicates, and the result named the object key without linking to the document.
 * Now a file that reached the bucket leaves the selection, a file that failed stays to
 * be tried again, and each uploaded key links to the document's page.
 */

import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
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

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const choose = (container: HTMLElement, ...names: string[]) => {
  const files = names.map((name) => new File(['%PDF'], name, { type: 'application/pdf' }));
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files } });
};

const uploadButton = () => screen.getByRole('button', { name: /^upload/i });

describe('UploadDocumentPanel after an upload', () => {
  beforeEach(() => {
    api.graphql.mockReset();
    api.graphql.mockImplementation(async ({ variables }: { variables: { fileName: string } }) => ({
      data: {
        uploadDocument: {
          presignedUrl: JSON.stringify({ url: `https://s3.example/${variables.fileName}`, fields: {} }),
          objectKey: `inbox/${variables.fileName}`,
          usePostMethod: 'true',
        },
      },
    }));
    // broken.pdf is refused by the bucket; every other file is stored.
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) =>
        url.endsWith('broken.pdf') ? { ok: false, status: 403, text: async () => '' } : { ok: true, status: 204 },
      ),
    );
    vi.spyOn(console, 'error').mockImplementation(() => {});
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('clears the uploaded file from the selection, so a second click uploads nothing again', async () => {
    const { container } = render(<UploadDocumentPanel />, { wrapper: English });
    choose(container, 'statement.pdf');
    expect(uploadButton()).toHaveTextContent('Upload (1 file)');

    fireEvent.click(uploadButton());

    await screen.findAllByText('Uploaded successfully', { exact: false });
    await waitFor(() => expect(screen.queryByText('statement.pdf')).toBeNull());
    expect(uploadButton()).toHaveTextContent(/^Upload$/);
  });

  it('keeps a file that failed selected, to be tried again', async () => {
    const { container } = render(<UploadDocumentPanel />, { wrapper: English });
    choose(container, 'statement.pdf', 'broken.pdf');

    fireEvent.click(uploadButton());

    await screen.findAllByText('Uploaded successfully', { exact: false });
    await waitFor(() => expect(uploadButton()).toHaveTextContent('Upload (1 file)'));
    expect(screen.getAllByText('broken.pdf', { exact: false }).length).toBeGreaterThan(0);
  });

  it("links each uploaded key to the document's page", async () => {
    const { container } = render(<UploadDocumentPanel />, { wrapper: English });
    choose(container, 'statement.pdf');

    fireEvent.click(uploadButton());

    const link = await screen.findByRole('link', { name: 'inbox/statement.pdf' });
    expect(link).toHaveAttribute('href', `#/documents/${encodeURIComponent('inbox/statement.pdf')}`);
  });

  it("writes each result line as one message, today's English under en", async () => {
    const { container } = render(<UploadDocumentPanel />, { wrapper: English });
    choose(container, 'statement.pdf');

    fireEvent.click(uploadButton());

    expect(await screen.findByText('statement.pdf: Uploaded successfully')).toBeInTheDocument();
  });

  it('writes each result line from the catalog under fr-CA, with the French space before the colon', async () => {
    const French = ({ children }: { children: React.ReactNode }) => (
      <IntlProvider
        locale="fr-CA"
        defaultLocale="en"
        onError={() => undefined}
        messages={{
          'documents.upload.results.line': '{file}\u00a0: {result}',
          'documents.upload.results.success': 'Téléversé avec succès',
        }}
      >
        {children}
      </IntlProvider>
    );
    const { container } = render(<UploadDocumentPanel />, { wrapper: French });
    choose(container, 'statement.pdf');

    fireEvent.click(uploadButton());

    // The no-break space before the colon is the catalog's; the matcher collapses spaces, so it is read from the node.
    const line = await screen.findByText(/^statement\.pdf\s:\sTéléversé avec succès$/, {}, { timeout: 3000 });
    expect(line.textContent).toContain('statement.pdf\u00a0: Téléversé avec succès');
    expect(screen.queryByText('statement.pdf: Uploaded successfully')).toBeNull();
  });
});
