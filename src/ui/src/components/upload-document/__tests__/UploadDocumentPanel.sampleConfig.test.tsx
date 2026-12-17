// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Which configuration a sample document is uploaded with.
 *
 * A sample names the profile it is tuned for. When that profile exists (the stack
 * deploys it, or it was imported earlier) it is pre-selected. When the user cannot
 * see it and the library has no configuration of that name, which is the case for
 * a stack-managed profile outside the user's configuration scope, the import the
 * panel offers cannot succeed, and the error says what to do instead.
 */

import React from 'react';
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: vi.fn() }),
}));

vi.mock('../../../contexts/settings', () => ({
  default: () => ({ settings: { InputBucket: 'input-bucket' } }),
}));

const state = vi.hoisted(() => ({
  versions: [] as { versionName: string; isActive?: boolean }[],
  uploadSample: vi.fn(),
  getFile: vi.fn(),
  saveAsNewVersion: vi.fn(),
}));

vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({
    versions: state.versions,
    getVersionOptions: () => state.versions.map((v) => ({ label: v.versionName, value: v.versionName })),
    saveAsNewVersion: state.saveAsNewVersion,
  }),
}));

const LENDING = {
  id: 'lending_package',
  name: 'Lending Package',
  description: 'Multi-page mortgage loan packet',
  kind: 'file',
  s3Key: 'samples/lending_package.pdf',
  configId: 'lending-package-pipeline',
};

vi.mock('../../../hooks/use-sample-documents', () => ({
  default: () => ({ listSamples: vi.fn(async () => [LENDING]), uploadSample: state.uploadSample }),
}));

vi.mock('../../../hooks/use-configuration-library', () => ({
  default: () => ({ getFile: state.getFile }),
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

const chooseLendingSample = async () => {
  const wrapper = createWrapper(document.body);
  act(() => {
    wrapper.findSegmentedControl()!.findSegments()[1].click();
  });
  await waitFor(() => expect(wrapper.findAllSelects().length).toBeGreaterThan(1));
  const sampleSelect = wrapper.findAllSelects()[wrapper.findAllSelects().length - 1];
  act(() => sampleSelect.openDropdown());
  await waitFor(() => expect(sampleSelect.findDropdown().findOptions().length).toBeGreaterThan(0));
  act(() => sampleSelect.selectOption(1));
  return wrapper;
};

describe('UploadDocumentPanel sample configuration', () => {
  beforeEach(() => {
    state.uploadSample.mockReset();
    state.getFile.mockReset();
    state.saveAsNewVersion.mockReset();
  });

  it('pre-selects a profile the stack deployed, and imports nothing', async () => {
    state.versions = [{ versionName: 'default', isActive: true }, { versionName: 'lending-package-pipeline' }];
    render(<UploadDocumentPanel />, { wrapper: English });
    await chooseLendingSample();

    expect(
      await screen.findByText(/tuned for the “lending-package-pipeline” configuration profile, which has been pre-selected/),
    ).toBeTruthy();
    expect(screen.queryByText(/already-imported/)).toBeNull();
  });

  it('explains a profile the user cannot see that the library cannot supply', async () => {
    state.versions = [{ versionName: 'default', isActive: true }];
    state.getFile.mockResolvedValue(null);
    render(<UploadDocumentPanel />, { wrapper: English });
    const wrapper = await chooseLendingSample();

    const submit = wrapper.findAllButtons().find((b) => b.getElement().className.includes('variant-primary'));
    expect(submit).toBeTruthy();
    act(() => submit!.click());

    expect(
      await screen.findByText(
        /could not be loaded from the configuration library\. If it is a stack-managed profile your access does not include/,
      ),
    ).toBeTruthy();
    expect(state.saveAsNewVersion).not.toHaveBeenCalled();
    expect(state.uploadSample).not.toHaveBeenCalled();
  });
});
