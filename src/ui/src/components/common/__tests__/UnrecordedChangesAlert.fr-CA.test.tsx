// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The unrecorded-changes warning and the no-profiles-in-scope alert under `fr-CA` with a marked
 * catalog: the headers, and the sentences with their bold profile name and revision, come from the
 * catalog. The profile name and the revision label (`r2`) are data and stay as given.
 */
import React from 'react';
import { act, render, screen } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

import UnrecordedChangesAlert from '../UnrecordedChangesAlert';
import NoConfigProfilesInScopeAlert from '../NoConfigProfilesInScopeAlert';

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const FIXTURE_DATA = [
  // The profile name and the revision label are data.
  'MyI9',
  'r2',
  // Cloudscape's own French built-in: the warning and information icons' labels.
  'Avertissement',
  'Informations',
];

describe('UnrecordedChangesAlert under fr-CA', () => {
  it('shows only catalog text with a revision number', async () => {
    const { container } = renderWithIntl(
      <UnrecordedChangesAlert profileName="MyI9" publishedRevision={2} profileMatchesPublished={false} />,
      FR_CA,
    );
    await screen.findByText(/⟦New documents do not run this configuration⟧/);
    expect(screen.getByText('r2').tagName).toBe('STRONG');
    expect(screen.getByText('MyI9').tagName).toBe('STRONG');
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('shows only catalog text without a revision number', async () => {
    const { container } = renderWithIntl(
      <UnrecordedChangesAlert profileName="MyI9" publishedRevision={null} profileMatchesPublished={false} />,
      FR_CA,
    );
    await screen.findByText(/⟦New documents do not run this configuration⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
    expect(container.textContent).toContain('⟦its published revision⟧');
  });
});

describe('NoConfigProfilesInScopeAlert under fr-CA', () => {
  it('shows only catalog text', async () => {
    const { container } = renderWithIntl(<NoConfigProfilesInScopeAlert />, FR_CA);
    await screen.findByText(/⟦No configuration profiles in your scope⟧/);
    expect(textOutsideCatalog(container, { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('is worded in English without an IntlProvider, as Capacity Planning renders it in its tests', () => {
    render(<NoConfigProfilesInScopeAlert />);
    expect(screen.getByText('No configuration profiles in your scope')).toBeInTheDocument();
    expect(
      screen.getByText(
        "Your account can use only the configuration profiles in its scope, and none of this deployment's profiles are in it. Ask an administrator to add one to your scope.",
      ),
    ).toBeInTheDocument();
  });

  it('follows a language switch', async () => {
    const view = renderWithIntl(<NoConfigProfilesInScopeAlert />, FR_CA);
    await screen.findByText(/⟦No configuration profiles in your scope⟧/);
    await act(async () => view.setLocale('en'));
    expect(await screen.findByText('No configuration profiles in your scope')).toBeInTheDocument();
  });
});
