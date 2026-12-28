// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Reprocess dialog keeps the chosen profile's name, not its option, so after a language
 * switch the profile field shows « {name} (Active) » in the new language (ruling 25).
 */
import React from 'react';
import { screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { setFixtureCatalog } from '../../../test-utils/i18nCatalogsMock';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../run-plan/run-plan-api', () => ({ getReprocessOptions: vi.fn(() => new Promise(() => undefined)) }));
// The profile list words its active entry with the current language, as the real hook does.
vi.mock('../../../hooks/use-configuration-versions', async () => {
  const { useCallback } = await import('react');
  const { useIntl } = await import('react-intl');
  const versions = [{ versionName: 'claims', isActive: true }, { versionName: 'lending' }];
  const useConfigurationVersions = () => {
    const intl = useIntl();
    const getVersionOptions = useCallback(
      () => [
        {
          value: 'claims',
          label: intl.formatMessage({ id: 'common.configProfileOptions.active', defaultMessage: '{name} (Active)' }, { name: 'claims' }),
        },
        { value: 'lending', label: 'lending' },
      ],
      [intl],
    );
    return { versions, getVersionOptions };
  };
  return { default: useConfigurationVersions };
});
vi.mock('../../../hooks/use-configuration', () => ({ default: () => ({ mergedConfig: null, loading: false, error: null }) }));
vi.mock('../ConfigRevisionSelector', () => ({ default: () => null }));

import ReprocessDocumentModal from '../ReprocessDocumentModal';

const profileField = () => createWrapper(document.body).findModal()!.findContent().findSelect()!;

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('the Reprocess dialog’s profile across a language switch', () => {
  it('shows the active profile in the new language', async () => {
    const view = renderWithIntl(
      <ReprocessDocumentModal
        visible
        onDismiss={vi.fn()}
        onConfirm={vi.fn()}
        selectedItems={[{ objectKey: 'in/a.pdf', objectStatus: 'COMPLETED' }] as never}
      />,
      { enabledLocales: ['en', 'fr-CA'] },
    );
    await waitFor(() => expect(profileField().findTrigger().getElement().textContent).toBe('claims (Active)'));

    setFixtureCatalog('fr-CA', { 'common.configProfileOptions.active': '{name} (actif)' });
    view.setLocale('fr-CA');
    await screen.findByText('claims (actif)');
    expect(profileField().findTrigger().getElement().textContent).toBe('claims (actif)');
  });
});
