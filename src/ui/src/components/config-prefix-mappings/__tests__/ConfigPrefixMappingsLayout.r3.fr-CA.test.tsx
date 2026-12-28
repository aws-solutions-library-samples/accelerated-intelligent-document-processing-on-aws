// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Round 3 of PR 4, the Prefix Mappings page under `fr-CA`: the delete dialogs keep their text while
 * they close, the Attribute mappings counter is formatted, the Tenants and mapping form texts no other
 * test renders, the server's text in the history panel and the Attribute mappings form is worded in
 * French, and the profile field shows the profile hook's error as given.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { formatDateTime } from '../../../i18n/format';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const { mockGraphql } = vi.hoisted(() => ({ mockGraphql: vi.fn() }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: mockGraphql }) }));

const roleState = vi.hoisted(() => ({ isAdmin: true, loading: false, sessionError: false, retrySession: vi.fn() }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => roleState }));

const versionsState = vi.hoisted(() => ({
  versions: [{ versionName: 'lending', isActive: true }],
  loading: false,
  error: null as string | null,
  fetchVersions: vi.fn(),
}));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => versionsState }));

const revisionState = vi.hoisted(() => ({
  revisions: [
    { revision: 9, published: true, createdAt: '2026-09-01T10:00:00Z' },
    { revision: 7, published: false, createdAt: '2026-08-29T10:00:00Z' },
  ],
  loading: false,
  error: null as string | null,
  loadRevisions: vi.fn(),
}));
vi.mock('../../../hooks/use-config-profile-revisions', () => ({ default: () => revisionState }));

import ConfigPrefixMappingsLayout from '../ConfigPrefixMappingsLayout';
import AttributeMappingsSection from '../AttributeMappingsSection';

const UPDATED = '2026-09-01T12:00:00Z';
const MAPPINGS = [
  {
    prefix: 'acme/invoices/',
    matchKind: 'prefix',
    configProfile: 'lending',
    configRevision: 7,
    metadataPrecedence: 'reject',
    enabled: true,
    description: 'Invoice intake',
    updatedAt: UPDATED,
    updatedBy: 'admin@example.com',
  },
  { prefix: 'acme/', matchKind: 'prefix', configProfile: 'broad', metadataPrecedence: 'metadata', enabled: false },
  { prefix: 'acme/statement.pdf', matchKind: 'exact', configProfile: 'broad', metadataPrecedence: 'mapping', enabled: true },
];
const TENANTS = [
  {
    tenantId: 'globex',
    prefixes: ['clients/globex/'],
    profilePattern: 'globex-*',
    grantedBy: ['tenant.globex'],
    description: 'Globex Corp',
    updatedAt: UPDATED,
    updatedBy: 'admin@example.com',
  },
];

const tenancy = vi.hoisted(() => ({ isolationMode: 'Strict', grantSource: 'IdpClaim', tenants: [] as unknown[] }));

const routeGraphql = ({ query }: { query: string }) => {
  if (query.includes('listConfigPrefixMappingHistory')) {
    return Promise.resolve({ data: { listConfigPrefixMappingHistory: { success: true, entries: [], nextBefore: null } } });
  }
  if (query.includes('listConfigPrefixMappings')) {
    return Promise.resolve({ data: { listConfigPrefixMappings: { success: true, mappings: MAPPINGS } } });
  }
  if (query.includes('listTenants')) {
    return Promise.resolve({ data: { listTenants: { success: true, ...tenancy } } });
  }
  if (query.includes('listConfigAttributeMappings')) {
    return Promise.resolve({ data: { listConfigAttributeMappings: { success: true, mappings: [] } } });
  }
  return Promise.resolve({ data: {} });
};

/** Fixture data and `Intl` output the page shows as they are. */
const ALLOWED = [
  ...MAPPINGS.flatMap((m) => [m.prefix, m.configProfile, m.description ?? '', m.updatedBy ?? '']).filter(Boolean),
  ...TENANTS.flatMap((t) => [t.tenantId, ...t.prefixes, t.profilePattern, ...t.grantedBy, t.description, t.updatedBy]),
  formatDateTime(new Date(UPDATED), 'fr-CA'),
  'acme/invoices/january.pdf',
  'acme/invoices',
  'clients/acme/',
  'acme-*',
  'tenant.acme',
  'Informations',
  'Avertissement',
  'Erreur',
  'Réussi',
  "Ignorer l'alerte",
];

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const renderPage = () => renderWithIntl(<ConfigPrefixMappingsLayout />, FR_CA);

/** The open Cloudscape modal whose header holds `header`. */
const dialogWith = async (header: RegExp): Promise<HTMLElement> => {
  const title = await screen.findByText(header, { selector: 'h2 *, h2' });
  const dialog = title.closest('[role="dialog"]');
  if (!(dialog instanceof HTMLElement)) throw new Error(`no dialog around ${header}`);
  return dialog;
};

beforeEach(() => {
  roleState.isAdmin = true;
  roleState.loading = false;
  roleState.sessionError = false;
  versionsState.versions = [{ versionName: 'lending', isActive: true }];
  versionsState.loading = false;
  versionsState.error = null;
  tenancy.isolationMode = 'Strict';
  tenancy.grantSource = 'IdpClaim';
  tenancy.tenants = TENANTS;
  mockGraphql.mockReset();
  mockGraphql.mockImplementation(routeGraphql);
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

/** The router, with the answer to one query replaced. */
const overrideQuery = (name: string, answer: () => Promise<unknown>) =>
  mockGraphql.mockImplementation((args: { query: string }) => (args.query.includes(name) ? answer() : routeGraphql(args)));

const SERVER_TEXT = 'An unexpected server error occurred. Request ID: r-1';
const SERVER_TEXT_FR = /⟦An unexpected server error occurred\. Request ID: ⟧r-1/;

/** Waits until the Cloudscape modal whose text matches `header` has started closing, and returns it. */
const closedModal = async (header: RegExp) => {
  const modal = createWrapper(document.body)
    .findAllModals()
    .find((m) => header.test(m.getElement().textContent ?? ''))!;
  await waitFor(() => expect(modal.isVisible()).toBe(false));
  return modal;
};

const settle = () => act(async () => new Promise((resolve) => setTimeout(resolve, 50)));

const listCalls = (name: string) => mockGraphql.mock.calls.filter(([args]) => String(args.query).includes(name));

describe('the delete dialogs of the Prefix Mappings page under fr-CA, while they close', () => {
  it('keeps the profile and the prefix in the delete mapping dialog while it closes', async () => {
    overrideQuery('deleteConfigPrefixMapping', () => Promise.resolve({ data: { deleteConfigPrefixMapping: { success: true } } }));
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Delete⟧/ })[0]);
    const dialog = await dialogWith(/⟦Delete prefix mapping⟧/);
    await within(dialog).findByText(/⟦Documents already processed/);
    fireEvent.click(within(dialog).getByRole('button', { name: /⟦Delete⟧/ }));
    const modal = await closedModal(/Delete prefix mapping/);
    await settle();
    // Cleared on close, the question read « Le profil  ne sera plus attribué … dans  ».
    expect(modal.getElement().textContent).toContain('lending');
    expect(modal.getElement().textContent).toContain('acme/invoices/');
  });

  it('keeps the tenant and the note for several tenants in the delete tenant dialog while it closes', async () => {
    const initech = {
      tenantId: 'initech',
      prefixes: ['clients/initech/'],
      profilePattern: 'initech-*',
      grantedBy: [],
      description: 'Initech',
    };
    tenancy.tenants = [...TENANTS, initech];
    overrideQuery('deleteTenant', () => {
      // The reload that follows the delete finds one tenant left, while the dialog still fades.
      tenancy.tenants = [initech];
      return Promise.resolve({ data: { deleteTenant: { success: true } } });
    });
    renderPage();
    await screen.findByText('Initech');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Delete tenant ⟧/ })[0]);
    const dialog = await dialogWith(/⟦Delete tenant⟧$/);
    await within(dialog).findByText(/⟦Documents, prefix mappings and profiles are not changed/);
    fireEvent.click(
      within(dialog)
        .getAllByRole('button', { name: /⟦Delete tenant⟧/ })
        .pop()!,
    );
    const modal = await closedModal(/Delete tenant/);
    await waitFor(() => expect(listCalls('listTenants')).toHaveLength(2));
    await settle();
    const text = modal.getElement().textContent ?? '';
    expect(text).toContain('globex');
    expect(text).toMatch(/⟦Documents, prefix mappings and profiles are not changed/);
    expect(text).not.toMatch(/This is the last tenant/);
  });
});

describe('the Attribute mappings section under fr-CA', () => {
  it('writes the counter of 1 000 attribute mappings with the French grouping', async () => {
    const many = Array.from({ length: 1000 }, (_, i) => ({
      attributeKey: `k${i}`,
      attributeValue: '"v"',
      configProfile: 'p',
      enabled: true,
    }));
    overrideQuery('listConfigAttributeMappings', () =>
      Promise.resolve({ data: { listConfigAttributeMappings: { success: true, mappings: many } } }),
    );
    const { container } = renderWithIntl(<AttributeMappingsSection />, FR_CA);
    await screen.findByRole('button', { name: /⟦Add attribute mapping⟧/ });
    const counter = `(${new Intl.NumberFormat('fr-CA').format(1000)})`;
    await waitFor(() => expect(container.textContent).toContain(counter));
    expect(counter).not.toBe('(1000)');
  }, 60000);

  const refuseSave = () =>
    overrideQuery('putConfigAttributeMapping', () =>
      Promise.resolve({ data: { putConfigAttributeMapping: { success: false, error: { type: 'Error', message: SERVER_TEXT } } } }),
    );

  const fillAndSave = async (addName: string | RegExp, saveName: string | RegExp) => {
    fireEvent.click(await screen.findByRole('button', { name: addName }));
    const dialog = (await screen.findAllByRole('dialog'))[0];
    const [key, value, profile] = within(dialog).getAllByRole('textbox');
    fireEvent.change(key, { target: { value: 'tier' } });
    fireEvent.change(value, { target: { value: 'gold' } });
    fireEvent.change(profile, { target: { value: 'gold-profile' } });
    fireEvent.click(within(dialog).getByRole('button', { name: saveName }));
    return dialog;
  };

  it("words the server's text of a refused save in French", async () => {
    refuseSave();
    renderWithIntl(<AttributeMappingsSection />, FR_CA);
    const dialog = await fillAndSave(/⟦Add attribute mapping⟧/, /⟦Save⟧/);
    expect(await within(dialog).findAllByText(SERVER_TEXT_FR)).not.toHaveLength(0);
  });

  it('keeps the server text as sent in English', async () => {
    refuseSave();
    renderWithIntl(<AttributeMappingsSection />);
    const dialog = await fillAndSave('Add attribute mapping', 'Save');
    expect(await within(dialog).findAllByText(SERVER_TEXT)).not.toHaveLength(0);
  });
});

describe('the change history panel under fr-CA', () => {
  const openHistory = async () => {
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Change history of/ })[0]);
  };

  it("words the server's text of a refused history read in French", async () => {
    overrideQuery('listConfigPrefixMappingHistory', () =>
      Promise.resolve({ data: { listConfigPrefixMappingHistory: { success: false, error: { type: 'Error', message: SERVER_TEXT } } } }),
    );
    await openHistory();
    await screen.findByText(SERVER_TEXT_FR);
  });

  it('shows the panel fallback in French when the server gives no text', async () => {
    overrideQuery('listConfigPrefixMappingHistory', () =>
      Promise.resolve({ data: { listConfigPrefixMappingHistory: { success: false, error: null } } }),
    );
    await openHistory();
    await screen.findByText(/⟦Failed to load the mapping history⟧/);
  });
});

describe('texts of the Prefix Mappings page that no other test renders, under fr-CA', () => {
  const openCreateTenant = async () => {
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Create tenant⟧/ })[0]);
    return dialogWith(/⟦Create tenant⟧/);
  };

  it('shows the rule for a tenant prefix that starts with a slash as catalog text', async () => {
    const dialog = await openCreateTenant();
    fireEvent.change(within(dialog).getByPlaceholderText('clients/acme/'), { target: { value: '/clients/' } });
    await within(dialog).findByText(/⟦A prefix must not start with '\/'/);
    expect(textOutsideCatalog(dialog, { allowed: [...ALLOWED, '/clients/'], attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows « No prefixes » in the tenant form once the last prefix is removed', async () => {
    const dialog = await openCreateTenant();
    fireEvent.click(within(dialog).getByRole('button', { name: /⟦Remove⟧/ }));
    await within(dialog).findByText(/⟦No prefixes⟧/);
    // « Élément supprimé » is Cloudscape's own French, the live announcement of a removed row.
    expect(textOutsideCatalog(dialog, { allowed: [...ALLOWED, 'Élément supprimé'], attributes: ['aria-label'] })).toEqual([]);
  });

  it('shows « Disabled » beside the switch of the mapping form once it is turned off', async () => {
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Edit⟧/ })[0]);
    const dialog = await dialogWith(/⟦Edit mapping for ⟧/);
    fireEvent.click(within(dialog).getByText(/⟦Active⟧/));
    await within(dialog).findByText(/⟦Disabled⟧/);
    expect(textOutsideCatalog(dialog, { allowed: [...ALLOWED, 'r9', 'r7'], attributes: ['aria-label'] })).toEqual([]);
  });
});

describe('the profile field of the mapping dialogs under fr-CA', () => {
  it("shows the profile hook's error text as given, in the Create and the Edit dialogs", async () => {
    versionsState.error = '⟦the profile hook words this⟧';
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Create mapping⟧/ })[0]);
    const create = await dialogWith(/⟦Create prefix mapping⟧/);
    await within(create).findAllByText('⟦the profile hook words this⟧');
    fireEvent.click(within(create).getByRole('button', { name: /⟦Cancel⟧/ }));
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Edit⟧/ })[0]);
    const edit = await dialogWith(/⟦Edit mapping for ⟧/);
    await within(edit).findAllByText('⟦the profile hook words this⟧');
  });
});
