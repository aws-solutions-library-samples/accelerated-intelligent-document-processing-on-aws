// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Upload page keeps the chosen profile's name, not its option, so after a language switch
 * the profile field shows « {name} (Active) » in the new language (ruling 25). The sample
 * picker's trigger shows only the sample's name, as the server sends it, so it needs no change.
 */
import React from 'react';
import { waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { setFixtureCatalog } from '../../../test-utils/i18nCatalogsMock';

// One value per hook for every render: the panel re-runs its effects when one changes identity.
const { SETTINGS, SAMPLE_DOCUMENTS, CONFIG_LIBRARY, PREFIX_MAPPINGS } = vi.hoisted(() => ({
  SETTINGS: { settings: { InputBucket: 'input-bucket' } },
  SAMPLE_DOCUMENTS: {
    listSamples: vi.fn(async () => [{ id: 'batch-1', name: 'Bank statements', s3Key: 'samples/batch-1/', kind: 'batch', fileCount: 3 }]),
    uploadSample: vi.fn(),
  },
  CONFIG_LIBRARY: { getFile: vi.fn() },
  PREFIX_MAPPINGS: { previewAssignment: vi.fn(async () => null) },
}));

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: vi.fn() }) }));
vi.mock('../../../contexts/settings', () => ({ default: () => SETTINGS }));
// The profile list words its active entry with the current language, as the real hook does.
vi.mock('../../../hooks/use-configuration-versions', async () => {
  const { useCallback } = await import('react');
  const { useIntl } = await import('react-intl');
  const versions = [{ versionName: 'default', isActive: true }];
  const saveAsNewVersion = () => Promise.resolve();
  const useConfigurationVersions = () => {
    const intl = useIntl();
    const getVersionOptions = useCallback(
      () => [
        {
          value: 'default',
          label: intl.formatMessage({ id: 'common.configProfileOptions.active', defaultMessage: '{name} (Active)' }, { name: 'default' }),
        },
      ],
      [intl],
    );
    return { versions, getVersionOptions, saveAsNewVersion };
  };
  return { default: useConfigurationVersions };
});
vi.mock('../../../hooks/use-sample-documents', () => ({ default: () => SAMPLE_DOCUMENTS }));
vi.mock('../../../hooks/use-configuration-library', () => ({ default: () => CONFIG_LIBRARY }));
vi.mock('../../common/ConfigRevisionSelector', () => ({ default: () => null }));
vi.mock('../../../hooks/use-config-prefix-mappings', () => ({ default: () => PREFIX_MAPPINGS }));

import UploadDocumentPanel from '../UploadDocumentPanel';

const triggers = () =>
  createWrapper()
    .findAllSelects()
    .map((select) => select.findTrigger().getElement().textContent);

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('the Upload page’s pickers across a language switch', () => {
  it('shows the active profile in the new language', async () => {
    const view = renderWithIntl(<UploadDocumentPanel />, { enabledLocales: ['en', 'fr-CA'] });
    await waitFor(() => expect(triggers()).toContain('default (Active)'));

    setFixtureCatalog('fr-CA', { 'common.configProfileOptions.active': '{name} (actif)' });
    view.setLocale('fr-CA');
    await waitFor(() => expect(triggers()).toContain('default (actif)'));
  });
});
