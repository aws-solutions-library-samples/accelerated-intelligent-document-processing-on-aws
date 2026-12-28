// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Prefix Mappings page under `fr-CA`, rendered from the marked catalog, in the states the
 * main French test does not reach: Strict isolation with no tenants and no mappings, the mapping
 * table and the profile list loading and empty, a failed mapping list, a failed save (an error and
 * the saved-with-warning type) shown in the page Alert, and the Tenants section loading and failing.
 */
import React from 'react';
import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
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

const UPDATED = '2026-09-01T12:00:00Z';
const MAPPINGS = [
  // Listed most specific first, as the server does; the broader one is shadowed by it.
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
const REASON = 'Governed by mapping acme/invoices/';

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
  if (query.includes('resolveConfigPrefixMapping')) {
    return Promise.resolve({
      data: {
        resolveConfigPrefixMapping: {
          success: true,
          assignment: { objectKey: 'acme/invoices/x.pdf', configProfile: 'lending', configRevision: 7, source: 'mapping', reason: REASON },
        },
      },
    });
  }
  return Promise.resolve({ data: {} });
};

/** Fixture data and `Intl` output the page shows as they are. */
const ALLOWED = [
  ...MAPPINGS.flatMap((m) => [m.prefix, m.configProfile, m.description ?? '', m.updatedBy ?? '']).filter(Boolean),
  ...TENANTS.flatMap((t) => [t.tenantId, ...t.prefixes, t.profilePattern, ...t.grantedBy, t.description, t.updatedBy]),
  // The dates, as `Intl` formats them for fr-CA (its "h", "min", "s" are not catalog text).
  formatDateTime(new Date(UPDATED), 'fr-CA'),
  // The placeholders are example values, not text to translate.
  'acme/invoices/january.pdf',
  'acme/invoices',
  'clients/acme/',
  'acme-*',
  'tenant.acme',
  // Cloudscape's own French built-ins: the Alert status icons' labels, the Alert dismiss
  // button and the Modal close button.
  'Informations',
  'Avertissement',
  'Erreur',
  'Réussi',
  "Ignorer l'alerte",
  'Fermer le modal',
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
  tenancy.isolationMode = 'Strict';
  tenancy.grantSource = 'IdpClaim';
  tenancy.tenants = [];
  mockGraphql.mockReset();
  mockGraphql.mockImplementation(routeGraphql);
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

const NEVER = new Promise<never>(() => {});

/** The router, with the answer to one query replaced. */
const overrideQuery = (name: string, answer: () => Promise<unknown>) =>
  mockGraphql.mockImplementation((args: { query: string }) => (args.query.includes(name) ? answer() : routeGraphql(args)));

const noMappings = () => Promise.resolve({ data: { listConfigPrefixMappings: { success: true, mappings: [] } } });

const checkCatalogOnly = (container: HTMLElement) =>
  expect(textOutsideCatalog(container, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);

describe('the Prefix Mappings page under fr-CA, empty and loading states', () => {
  it('takes the empty mapping table and the Strict empty tenant table from the catalog', async () => {
    overrideQuery('listConfigPrefixMappings', noMappings);
    const { container } = renderPage();
    await screen.findByText(/⟦No prefix mappings⟧/);
    await screen.findByText(/⟦No tenant boundary is checked yet/);
    expect(screen.queryByText(/⟦Without tenants, prefix mappings/)).toBeNull();
    checkCatalogOnly(container);
  });

  it('takes the mapping table loading text from the catalog while the list is read', async () => {
    overrideQuery('listConfigPrefixMappings', () => NEVER);
    const { container } = renderPage();
    await screen.findByText(/⟦Loading mappings\.\.\.⟧/);
    checkCatalogOnly(container);
  });

  it('takes the tenant table loading text from the catalog while the tenants are read', async () => {
    overrideQuery('listTenants', () => NEVER);
    const { container } = renderPage();
    await screen.findByText(/⟦Loading tenants\.\.\.⟧/);
    checkCatalogOnly(container);
  });

  it('takes the profile list loading text from the catalog while the profiles are read', async () => {
    versionsState.loading = true;
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Create mapping⟧/ })[0]);
    const dialog = await dialogWith(/⟦Create prefix mapping⟧/);
    await userEvent.click(within(dialog).getByRole('button', { name: /⟦Choose a profile⟧/ }));
    await screen.findByText(/⟦Loading configuration profiles\.\.\.⟧/);
    checkCatalogOnly(dialog);
  });

  it('takes the empty profile list text from the catalog when there are no profiles', async () => {
    versionsState.versions = [];
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Create mapping⟧/ })[0]);
    const dialog = await dialogWith(/⟦Create prefix mapping⟧/);
    await userEvent.click(within(dialog).getByRole('button', { name: /⟦Choose a profile⟧/ }));
    await screen.findByText(/⟦No configuration profiles⟧/);
    checkCatalogOnly(dialog);
  });
});

describe('the Prefix Mappings page under fr-CA, failures', () => {
  it('shows a failed mapping list in the page Alert as catalog text', async () => {
    overrideQuery('listConfigPrefixMappings', () => Promise.resolve({ data: { listConfigPrefixMappings: { success: false } } }));
    const { container } = renderPage();
    expect(await screen.findAllByText(/⟦Failed to load configuration prefix mappings⟧/)).not.toHaveLength(0);
    checkCatalogOnly(container);
  });

  it('shows a mapping list that throws in the page Alert as catalog text', async () => {
    overrideQuery('listConfigPrefixMappings', () => Promise.reject(new Error('network')));
    const { container } = renderPage();
    expect(await screen.findAllByText(/⟦Failed to load configuration prefix mappings⟧/)).not.toHaveLength(0);
    checkCatalogOnly(container);
  });

  const openEditAndSave = async () => {
    const view = renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Edit⟧/ })[0]);
    const dialog = await dialogWith(/⟦Edit mapping for ⟧/);
    fireEvent.click(within(dialog).getByRole('button', { name: /⟦Save⟧/ }));
    return { ...view, dialog };
  };

  it('shows a failed save with no server message in the page Alert as an error in catalog text', async () => {
    overrideQuery('putConfigPrefixMapping', () => Promise.resolve({ data: { putConfigPrefixMapping: { success: false } } }));
    const { container } = await openEditAndSave();
    expect(await screen.findAllByText(/⟦Failed to save the mapping⟧/)).not.toHaveLength(0);
    expect(container.ownerDocument.querySelector('[class*="alert"][class*="type-error"]')).not.toBeNull();
    checkCatalogOnly(container);
  });

  it('shows a partial-success save with no server message in the page Alert as a warning in catalog text', async () => {
    overrideQuery('putConfigPrefixMapping', () =>
      Promise.resolve({ data: { putConfigPrefixMapping: { success: false, error: { type: 'PartialSuccess' } } } }),
    );
    const { container } = await openEditAndSave();
    expect(await screen.findAllByText(/⟦Failed to save the mapping⟧/)).not.toHaveLength(0);
    expect(container.ownerDocument.querySelector('[class*="alert"][class*="type-warning"]')).not.toBeNull();
    checkCatalogOnly(container);
  });

  it('shows a save that throws in the page Alert as catalog text', async () => {
    overrideQuery('putConfigPrefixMapping', () => Promise.reject(new Error('network')));
    const { container } = await openEditAndSave();
    expect(await screen.findAllByText(/⟦Failed to save the mapping⟧/)).not.toHaveLength(0);
    checkCatalogOnly(container);
  });

  it('shows a failed tenant list in the Tenants section Alert as catalog text', async () => {
    overrideQuery('listTenants', () => Promise.resolve({ data: { listTenants: { success: false } } }));
    const { container } = renderPage();
    await screen.findByText(/⟦Failed to load tenants⟧/);
    checkCatalogOnly(container);
  });

  it('shows a tenant list that throws in the Tenants section Alert as catalog text', async () => {
    overrideQuery('listTenants', () => Promise.reject(new Error('network')));
    const { container } = renderPage();
    await screen.findByText(/⟦Failed to load tenants⟧/);
    checkCatalogOnly(container);
  });

  it('shows a failed tenant save in the Create tenant dialog Alert as catalog text', async () => {
    overrideQuery('putTenant', () => Promise.resolve({ data: { putTenant: { success: false } } }));
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Create tenant⟧/ })[0]);
    const dialog = await dialogWith(/⟦Create tenant⟧/);
    fireEvent.change(within(dialog).getByPlaceholderText('⟦acme⟧'), { target: { value: 'newco' } });
    fireEvent.change(within(dialog).getByPlaceholderText('clients/acme/'), { target: { value: 'clients/newco/' } });
    fireEvent.change(within(dialog).getByPlaceholderText('acme-*'), { target: { value: 'newco-*' } });
    fireEvent.click(within(dialog).getByRole('button', { name: /⟦Save tenant⟧/ }));
    await within(dialog).findByText(/⟦Failed to save the tenant⟧/);
    expect(
      textOutsideCatalog(dialog, { allowed: [...ALLOWED, 'newco', 'clients/newco/', 'newco-*'], attributes: ['aria-label'] }),
    ).toEqual([]);
  });
});
