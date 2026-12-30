// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Create Configuration Profile dialog after a language switch: the source profile chosen
 * stays chosen, and its field reads as the list words it now. The active profile's label is
 * catalog text (« {name} (actif) »), so a field that kept the option it was chosen with would
 * keep the old language.
 */
import React from 'react';
import { act, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog } from '../../../test-utils/markedCatalog';

const { mockGraphql } = vi.hoisted(() => ({ mockGraphql: vi.fn() }));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({
  generateClient: () => ({ graphql: mockGraphql }),
}));

import CreateConfigVersionModal from '../CreateConfigVersionModal';

const VERSIONS = [
  { versionName: 'default', isActive: true, description: 'The default profile' },
  { versionName: 'invoices', isActive: false },
];

beforeEach(() => {
  mockGraphql.mockReset();
  mockGraphql.mockImplementation(async ({ query }: { query: string }) =>
    query.includes('GetConfigVersions') ? { data: { getConfigVersions: { success: true, versions: VERSIONS } } } : { data: {} },
  );
});
afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Create Configuration Profile dialog, across a language switch', () => {
  it('keeps the chosen source profile and words it in the language chosen now', async () => {
    const view = renderWithIntl(
      <CreateConfigVersionModal
        visible
        onDismiss={() => undefined}
        deploymentArn="arn:aws:bedrock:us-east-1:123456789012:custom-model-deployment/abc123"
        jobName="invoice-extraction-v1"
        onSuccess={() => undefined}
      />,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() },
    );
    await screen.findByText(/⟦Create Configuration Profile with Custom Model⟧/);
    const select = createWrapper(createWrapper(document.body).findModal()!.getElement()).findSelect()!;
    act(() => select.openDropdown());
    await waitFor(() => expect(select.findDropdown().findOptions()).toHaveLength(2));
    // The list is sorted by name: the active profile, default, comes first.
    act(() => select.selectOption(1));
    expect(select.findTrigger().getElement().textContent).toContain('default⟦ (Active)⟧');

    view.setLocale('en');
    await waitFor(() => expect(select.findTrigger().getElement().textContent).toContain('default (Active)'));
    expect(select.findTrigger().getElement().textContent).not.toContain('⟦');

    view.setLocale('fr-CA');
    await waitFor(() => expect(select.findTrigger().getElement().textContent).toContain('default⟦ (Active)⟧'));
  });
});
