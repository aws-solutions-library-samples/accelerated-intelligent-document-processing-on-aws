// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Skip All Reviews by profile keeps the chosen profile's name, not its option, so after a
 * language switch the profile field shows « {name} (Active) » in the new language (ruling 25).
 */
import React from 'react';
import { act, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { setFixtureCatalog } from '../../../test-utils/i18nCatalogsMock';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../bulk-review-api', () => ({ dryRunBulkSkip: vi.fn(() => new Promise(() => undefined)), runBulkSkip: vi.fn() }));
// The profile list words its active entry with the current language, as the real hook does.
vi.mock('../../../hooks/use-configuration-versions', async () => {
  const { useCallback } = await import('react');
  const { useIntl } = await import('react-intl');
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
    return { getVersionOptions, loading: false };
  };
  return { default: useConfigurationVersions };
});

import BulkSkipModal from '../BulkSkipModal';

const profileField = () => createWrapper(document.body).findModal()!.findContent().findSelect()!;

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('Skip All Reviews by profile across a language switch', () => {
  it('shows the chosen profile in the new language', async () => {
    const view = renderWithIntl(<BulkSkipModal mode="PROFILE" onDismiss={vi.fn()} onFinished={vi.fn()} onJobStarted={vi.fn()} />, {
      enabledLocales: ['en', 'fr-CA'],
    });
    act(() => profileField().openDropdown());
    act(() => profileField().selectOptionByValue('claims'));
    expect(profileField().findTrigger().getElement().textContent).toBe('claims (Active)');

    setFixtureCatalog('fr-CA', { 'common.configProfileOptions.active': '{name} (actif)' });
    view.setLocale('fr-CA');
    await screen.findByText('claims (actif)');
    expect(profileField().findTrigger().getElement().textContent).toBe('claims (actif)');
  });
});
