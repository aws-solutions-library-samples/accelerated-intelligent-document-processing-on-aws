// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Create New Configuration Profile dialog under `fr-CA` with a marked catalog: its title,
 * buttons, fields, help and constraint texts, the Copy from profile drop-down, and every error
 * it can show come from the catalog. Profile names are data and stay as typed. The English of
 * the messages with an argument is pinned to the text they replaced.
 */
import React from 'react';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { IntlProvider } from 'react-intl';
import { render as rtlRender } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const PROFILES = [
  { versionName: 'default', isActive: false },
  { versionName: 'lending', isActive: true },
];
const fetchVersion = vi.fn();
const saveAsNewVersion = vi.fn();
// The real hook words a profile's option label (" (Active)") from the catalog: here the label is marked under fr-CA,
// read from the UI's intl each time the options are built, so an option kept in state would keep the old language.
vi.mock('../../../hooks/use-configuration-versions', async () => {
  const { useIntl } = await import('react-intl');
  const useConfigurationVersions = () => {
    const intl = useIntl();
    return {
      versions: PROFILES,
      getVersionOptions: () =>
        PROFILES.map((p) => ({ label: intl.locale === 'fr-CA' ? `⟦${p.versionName}⟧` : p.versionName, value: p.versionName })),
      fetchVersion,
      saveAsNewVersion,
    };
  };
  return { default: useConfigurationVersions };
});
vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ isAdmin: true, isAuthor: false, allowedConfigVersions: null, loading: false }),
}));

import CreateConfigProfileModal from '../CreateConfigProfileModal';

beforeEach(() => {
  fetchVersion.mockReset();
  saveAsNewVersion.mockReset();
  fetchVersion.mockResolvedValue({ schema: {}, default: {}, custom: {} });
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const FIXTURE_DATA = [
  // Profile names, typed or stored.
  'lending',
  'default',
  'new-profile',
  'lending-copy',
  'my profile!',
  // The server's own reason, shown as it is.
  'Configuration validation failed',
  // Cloudscape's own French built-ins: the information alert's icon label and the dismiss label.
  'Informations',
  'Erreur',
  'Fermer',
  'Fermer le modal',
];

const modal = () => createWrapper(document.body).findModal()!.getElement();

const create = async (name: string) => {
  const user = userEvent.setup();
  await user.type(screen.getByPlaceholderText(/⟦e\.g\., my-custom-config⟧/), name);
  await user.click(screen.getByRole('button', { name: /⟦Create profile⟧/ }));
};

describe('CreateConfigProfileModal under fr-CA', () => {
  it('shows only catalog text, and in its drop-down', async () => {
    renderWithIntl(<CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="lending" onCreated={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Create New Configuration Profile⟧/);
    expect(textOutsideCatalog(modal(), { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);

    const select = createWrapper(document.body).findSelect()!;
    act(() => select.openDropdown());
    expect(textOutsideCatalog(document.body, { allowed: FIXTURE_DATA, attributes: ['aria-label'] })).toEqual([]);
  });

  it.each([
    ['my profile!', /⟦Profile name can only contain letters, numbers, periods, hyphens, and underscores\.⟧/],
    ['a'.repeat(51), /⟦Profile name cannot exceed 50 characters\.⟧/],
    ['default', /⟦Cannot use "default" as a profile name — it is reserved\.⟧/],
  ])('words the error for %s from the catalog', async (name, expected) => {
    renderWithIntl(<CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="lending" onCreated={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Create New Configuration Profile⟧/);
    await create(name);
    await screen.findByText(expected);
    expect(textOutsideCatalog(modal(), { allowed: [...FIXTURE_DATA, name] })).toEqual([]);
  });

  it('words the name-taken error from the catalog, with the name as typed', async () => {
    renderWithIntl(<CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="default" onCreated={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Create New Configuration Profile⟧/);
    await create('lending');
    await screen.findByText(/⟦A configuration profile named "⟧lending⟦" already exists\. Please choose a different name\.⟧/);
    expect(saveAsNewVersion).not.toHaveBeenCalled();
  });

  it('words the fallback when the save fails with no reason, and shows a server reason as it is', async () => {
    saveAsNewVersion.mockResolvedValueOnce({ success: false });
    renderWithIntl(<CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="lending" onCreated={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Create New Configuration Profile⟧/);
    await create('new-profile');
    await screen.findByText(/⟦Failed to create configuration profile\.⟧/);
    expect(textOutsideCatalog(modal(), { allowed: FIXTURE_DATA })).toEqual([]);
  });

  it('shows the server reason as it is', async () => {
    saveAsNewVersion.mockResolvedValueOnce({ success: false, error: 'Configuration validation failed' });
    renderWithIntl(<CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="lending" onCreated={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Create New Configuration Profile⟧/);
    await create('new-profile');
    await screen.findByText('Configuration validation failed');
  });

  it('stores the copy description in the language of the person creating the profile', async () => {
    saveAsNewVersion.mockResolvedValueOnce({ success: true });
    const onCreated = vi.fn();
    renderWithIntl(<CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="lending" onCreated={onCreated} />, FR_CA);
    await screen.findByText(/⟦Create New Configuration Profile⟧/);
    await create('lending-copy');
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect(saveAsNewVersion.mock.calls[0][2]).toBe('⟦Copied from ⟧lending');
  });

  it('words a thrown error with a server code in French, and as sent in English after a switch', async () => {
    fetchVersion.mockRejectedValueOnce(new Error('BAD_ARGUMENT: the source is gone'));
    const view = renderWithIntl(
      <CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="lending" onCreated={vi.fn()} />,
      FR_CA,
    );
    await screen.findByText(/⟦Create New Configuration Profile⟧/);
    await create('new-profile');
    await waitFor(() => expect(modal().textContent).toContain('the source is gone'));
    expect(modal().textContent).toContain('⟦');
    expect(modal().textContent).not.toContain('BAD_ARGUMENT: the source is gone');
    expect(modal().textContent).not.toContain('[object Object]');

    view.setLocale('en');
    await waitFor(() => expect(modal().textContent).toContain('BAD_ARGUMENT: the source is gone'));
  });
});

describe('CreateConfigProfileModal across a language switch', () => {
  it('rewords the error it shows, with the name as typed', async () => {
    // Rendered in fr-CA with the marked catalog (a fixture catalog cannot be given for en), then switched to en.
    const view = renderWithIntl(
      <CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="default" onCreated={vi.fn()} />,
      FR_CA,
    );
    await screen.findByText(/⟦Create New Configuration Profile⟧/);
    await create('lending');
    expect(
      await screen.findByText('⟦A configuration profile named "⟧lending⟦" already exists. Please choose a different name.⟧'),
    ).toBeInTheDocument();

    view.setLocale('en');
    expect(
      await screen.findByText('A configuration profile named "lending" already exists. Please choose a different name.'),
    ).toBeInTheDocument();
    expect(saveAsNewVersion).not.toHaveBeenCalled();
  });
});

describe('CreateConfigProfileModal source profile across a language switch', () => {
  it('words the chosen source in the new language, resets nothing, and creates from the profile name, not the label', async () => {
    saveAsNewVersion.mockResolvedValue({ success: true });
    const view = renderWithIntl(
      <CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="lending" onCreated={vi.fn()} />,
      FR_CA,
    );
    await screen.findByText(/⟦Create New Configuration Profile⟧/);
    const trigger = () => createWrapper(document.body).findSelect()!.findTrigger().getElement().textContent;
    expect(trigger()).toContain('⟦lending⟧');
    const user = userEvent.setup();
    await user.type(screen.getByPlaceholderText(/⟦e\.g\., my-custom-config⟧/), 'lending-copy');

    view.setLocale('en');
    await waitFor(() => expect(trigger()).toContain('lending'));
    expect(trigger()).not.toContain('⟦');
    expect(screen.getByPlaceholderText('e.g., my-custom-config')).toHaveValue('lending-copy');
    expect(fetchVersion).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: 'Create profile' }));
    await waitFor(() => expect(saveAsNewVersion).toHaveBeenCalled());
    expect(fetchVersion).toHaveBeenCalledWith('lending');
    expect(saveAsNewVersion.mock.calls[0][0]).toMatchObject({ copyOf: 'lending' });
    expect(saveAsNewVersion.mock.calls[0][2]).toBe('Copied from lending');
  });

  it('preselects the active profile, or the first, when no source is named', async () => {
    renderWithIntl(<CreateConfigProfileModal visible onDismiss={vi.fn()} onCreated={vi.fn()} />, FR_CA);
    await screen.findByText(/⟦Create New Configuration Profile⟧/);
    expect(createWrapper(document.body).findSelect()!.findTrigger().getElement().textContent).toContain('⟦lending⟧');
  });
});

describe('CreateConfigProfileModal in English', () => {
  const english = (ui: React.ReactElement) =>
    rtlRender(
      <IntlProvider locale="en" defaultLocale="en">
        {ui}
      </IntlProvider>,
    );

  it('stores the old English copy description', async () => {
    saveAsNewVersion.mockResolvedValueOnce({ success: true });
    const onCreated = vi.fn();
    english(<CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="lending" onCreated={onCreated} />);
    const user = userEvent.setup();
    await user.type(screen.getByPlaceholderText('e.g., my-custom-config'), 'lending-copy');
    await user.click(screen.getByRole('button', { name: 'Create profile' }));
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    expect(saveAsNewVersion.mock.calls[0][2]).toBe('Copied from lending');
  });

  it('keeps the old English of every error', async () => {
    const user = userEvent.setup();
    english(<CreateConfigProfileModal visible onDismiss={vi.fn()} defaultSourceVersion="default" onCreated={vi.fn()} />);
    const type = async (name: string) => {
      const input = screen.getByPlaceholderText('e.g., my-custom-config');
      await user.clear(input);
      await user.type(input, name);
      await user.click(screen.getByRole('button', { name: 'Create profile' }));
    };
    await type('lending');
    expect(
      await screen.findByText('A configuration profile named "lending" already exists. Please choose a different name.'),
    ).toBeInTheDocument();
    await type('a'.repeat(51));
    expect(await screen.findByText('Profile name cannot exceed 50 characters.')).toBeInTheDocument();
    await type('default');
    expect(await screen.findByText('Cannot use "default" as a profile name — it is reserved.')).toBeInTheDocument();
    expect(
      screen.getByText("Letters, numbers, periods, hyphens, underscores. Max 50 characters. Cannot be 'default'."),
    ).toBeInTheDocument();
  });
});
