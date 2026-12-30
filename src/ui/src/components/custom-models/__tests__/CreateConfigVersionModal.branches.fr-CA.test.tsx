// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The job page's Create Configuration Profile dialog under `fr-CA` with a marked catalog: the
 * source profile list when the deployment has no profiles and while the profiles load.
 */

import React from 'react';
import { act, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

const { mockGraphql } = vi.hoisted(() => ({ mockGraphql: vi.fn() }));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: mockGraphql }),
}));

import CreateConfigVersionModal from '../CreateConfigVersionModal';

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

beforeEach(() => {
  mockGraphql.mockReset();
});
afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const openSourceList = async () => {
  renderWithIntl(
    <CreateConfigVersionModal
      visible
      onDismiss={() => undefined}
      deploymentArn="arn:aws:bedrock:us-east-1:123456789012:custom-model-deployment/abc123"
      jobName="invoice-extraction-v1"
      onSuccess={() => undefined}
    />,
    FR_CA,
  );
  await screen.findByText(/⟦Create Configuration Profile with Custom Model⟧/);
  const select = createWrapper(createWrapper(document.body).findModal()!.getElement()).findSelect()!;
  act(() => select.openDropdown());
  return select;
};

describe('the Create Configuration Profile dialog under fr-CA', () => {
  it('shows the catalog text in the source profile list when there are no profiles', async () => {
    mockGraphql.mockResolvedValue({ data: { getConfigVersions: { success: true, versions: [] } } });
    const select = await openSourceList();
    await waitFor(() => expect(select.findDropdown().getElement().textContent).toContain('⟦No configuration profiles available⟧'));
    expect(textOutsideCatalog(select.findDropdown().getElement()!, { allowed: ['invoice-extraction-v1'] })).toEqual([]);
  });

  it('shows the catalog text in the source profile list while the profiles load', async () => {
    mockGraphql.mockImplementation(() => new Promise(() => undefined));
    const select = await openSourceList();
    await waitFor(() => expect(select.findDropdown().getElement().textContent).toContain('⟦Loading configuration profiles...⟧'));
    expect(textOutsideCatalog(select.findDropdown().getElement()!, { allowed: ['invoice-extraction-v1'] })).toEqual([]);
  });
});
