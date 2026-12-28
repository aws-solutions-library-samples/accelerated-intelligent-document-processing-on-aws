// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Prefix Mappings page under `fr-CA`, rendered from the marked catalog: every text it
 * shows comes from the catalog, apart from fixture data (prefixes, profiles, tenant ids,
 * people, server reasons) and the dates and numbers `Intl` formats. Checked for the page
 * with its Tenants section, the Test a key section, the create and delete dialogs of both
 * mappings and tenants, the access gates, and the info panel.
 */
import React from 'react';
import { fireEvent, screen, within } from '@testing-library/react';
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
import ToolsPanel from '../tools-panel';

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
  // The sentence the backend writes for Test a key, and a source code, are shown as the server sent
  // them (docs/web-ui.md, What stays English: "the sentence the backend writes to say which
  // configuration profile a document key gets and why").
  REASON,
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

describe('the Prefix Mappings page under fr-CA', () => {
  it('takes every text of the page and its Tenants section from the catalog', async () => {
    const { container } = renderPage();
    await screen.findByText('Invoice intake');
    await screen.findByText('Globex Corp');
    await screen.findByText(/⟦Configuration Prefix Mappings⟧/);
    // The shadowing warning, the badges and the strict-isolation and grant notices are all on screen.
    expect(screen.getByText(/⟦Does not apply under ⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦Strict tenant isolation is on⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦Tenants are granted by the identity provider⟧/)).toBeInTheDocument();
    expect(textOutsideCatalog(container, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });

  it('takes the Off notice and the Api grant notice from the catalog', async () => {
    tenancy.isolationMode = 'Off';
    tenancy.grantSource = 'Api';
    tenancy.tenants = [];
    const { container } = renderPage();
    await screen.findByText(/⟦Tenant isolation mode is Off⟧/);
    await screen.findByText(/⟦Without tenants, prefix mappings/);
    await screen.findByText(/⟦Tenants are granted by an entitlement system⟧/);
    expect(textOutsideCatalog(container, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });

  it('takes the Test a key section, its result and its failure from the catalog', async () => {
    const { container } = renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getByText(/⟦Test a key⟧/));
    fireEvent.change(screen.getByPlaceholderText('acme/invoices/january.pdf'), { target: { value: 'acme/invoices/x.pdf' } });
    fireEvent.click(screen.getByRole('button', { name: /⟦Resolve⟧/ }));
    await screen.findByText(REASON);
    expect(screen.getByText(/⟦Profile ⟧/)).toBeInTheDocument();
    // The result's source code, as the server sent it; allowed here only, where it is shown.
    expect(container.textContent).toContain('mapping');
    expect(textOutsideCatalog(container, { allowed: [...ALLOWED, 'mapping'], attributes: ['aria-label'] })).toEqual([]);

    mockGraphql.mockImplementation((args: { query: string }) =>
      args.query.includes('resolveConfigPrefixMapping') ? Promise.reject(new Error('network')) : routeGraphql(args),
    );
    fireEvent.click(screen.getByRole('button', { name: /⟦Resolve⟧/ }));
    await screen.findByText(/⟦Could not resolve that key/);
    expect(textOutsideCatalog(container, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });

  it('takes the create mapping dialog, its rule errors and its refuse warning from the catalog', async () => {
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Create mapping⟧/ })[0]);
    const dialog = await dialogWith(/⟦Create prefix mapping⟧/);
    const prefixInput = within(dialog).getByPlaceholderText('acme/invoices');
    // A prefix that fails a rule shows the rule from the catalog.
    fireEvent.change(prefixInput, { target: { value: '/acme' } });
    await within(dialog).findByText(/⟦A mapping prefix must not start with/);
    // An existing one shows the duplicate refusal, and a valid one the live "Saved as" note.
    fireEvent.change(prefixInput, { target: { value: 'acme/invoices' } });
    await within(dialog).findByText(/⟦' already exists/);
    fireEvent.change(prefixInput, { target: { value: 'acme/new' } });
    await within(dialog).findByText(/⟦Saved as ⟧/);
    fireEvent.click(within(dialog).getByText(/⟦Refuse the conflict⟧/));
    await within(dialog).findByText(/⟦refused⟧/);
    expect(textOutsideCatalog(dialog, { allowed: [...ALLOWED, 'acme/new/', 'acme/new'], attributes: ['aria-label'] })).toEqual([]);

    // The exact-key mode has its own label, help and placeholder.
    fireEvent.click(within(dialog).getByText(/⟦One exact object key⟧/));
    await within(dialog).findByText(/⟦Relative to the Input bucket root; a trailing/);
    expect(
      textOutsideCatalog(dialog, {
        allowed: [...ALLOWED, 'acme/new', 'acme/invoices/2026-01-statement.pdf'],
        attributes: ['aria-label'],
      }),
    ).toEqual([]);
  });

  it.each([
    ['starts with /', '/acme', /⟦A mapping prefix must not start with '\/'/],
    ['holds //', 'acme//x', /⟦A mapping prefix must not contain '\/\/'/],
    ['has a . segment', 'acme/../x', /⟦A mapping prefix must not contain '\.' or '\.\.' path segments\.⟧/],
  ])('shows the refusal for a prefix that %s as catalog text', async (_what, prefix, refusal) => {
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Create mapping⟧/ })[0]);
    const dialog = await dialogWith(/⟦Create prefix mapping⟧/);
    fireEvent.change(within(dialog).getByPlaceholderText('acme/invoices'), { target: { value: prefix } });
    await within(dialog).findByText(refusal);
    expect(textOutsideCatalog(dialog, { allowed: [...ALLOWED, prefix], attributes: ['aria-label'] })).toEqual([]);
  });

  it('takes the edit and delete mapping dialogs from the catalog', async () => {
    renderPage();
    await screen.findByText('Invoice intake');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Edit⟧/ })[0]);
    const edit = await dialogWith(/⟦Edit mapping for ⟧/);
    expect(textOutsideCatalog(edit, { allowed: [...ALLOWED, 'r9', 'r7'], attributes: ['aria-label'] })).toEqual([]);
    fireEvent.click(within(edit).getByRole('button', { name: /⟦Cancel⟧/ }));

    fireEvent.click(screen.getAllByRole('button', { name: /⟦Delete⟧/ })[0]);
    const remove = await dialogWith(/⟦Delete prefix mapping⟧/);
    await within(remove).findByText(/⟦Documents already processed/);
    expect(textOutsideCatalog(remove, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });

  it('takes the create, edit and delete tenant dialogs and their rule errors from the catalog', async () => {
    renderPage();
    await screen.findByText('Globex Corp');
    fireEvent.click(screen.getByRole('button', { name: /⟦Create tenant⟧/ }));
    const create = await dialogWith(/⟦Create tenant⟧/);
    fireEvent.change(within(create).getByPlaceholderText('⟦acme⟧'), { target: { value: 'Bad ID' } });
    fireEvent.change(within(create).getByPlaceholderText('clients/acme/'), { target: { value: 'clients/bad' } });
    fireEvent.change(within(create).getByPlaceholderText('acme-*'), { target: { value: 'bad*' } });
    await within(create).findByText(/⟦Lowercase letters, digits and hyphens/);
    await within(create).findByText(/⟦A tenant prefix is a folder/);
    await within(create).findByText(/⟦Use a literal stem/);
    expect(textOutsideCatalog(create, { allowed: [...ALLOWED, 'Bad ID', 'clients/bad', 'bad*'], attributes: ['aria-label'] })).toEqual([]);
    fireEvent.click(within(create).getByRole('button', { name: /⟦Cancel⟧/ }));

    fireEvent.click(screen.getByRole('button', { name: /⟦Edit tenant ⟧/ }));
    const edit = await dialogWith(/⟦Edit tenant ⟧/);
    expect(textOutsideCatalog(edit, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
    fireEvent.click(within(edit).getByRole('button', { name: /⟦Cancel⟧/ }));

    fireEvent.click(screen.getByRole('button', { name: /⟦Delete tenant ⟧/ }));
    const remove = await dialogWith(/⟦Delete tenant⟧$/);
    await within(remove).findByText(/This is the last tenant/);
    expect(textOutsideCatalog(remove, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });

  it('takes the delete tenant dialog from the catalog when other tenants remain', async () => {
    tenancy.tenants = [
      ...TENANTS,
      { tenantId: 'initech', prefixes: ['clients/initech/'], profilePattern: 'initech-*', grantedBy: [], description: 'Initech' },
    ];
    renderPage();
    await screen.findByText('Initech');
    fireEvent.click(screen.getAllByRole('button', { name: /⟦Delete tenant ⟧/ })[0]);
    const remove = await dialogWith(/⟦Delete tenant⟧$/);
    await within(remove).findByText(/⟦Documents, prefix mappings and profiles are not changed\. In strict isolation mode/);
    expect(within(remove).queryByText(/This is the last tenant/)).toBeNull();
    expect(
      textOutsideCatalog(remove, {
        allowed: [...ALLOWED, 'initech', 'clients/initech/', 'initech-*', 'Initech'],
        attributes: ['aria-label'],
      }),
    ).toEqual([]);
  });

  it('takes the access gates from the catalog', async () => {
    roleState.isAdmin = false;
    const denied = renderPage();
    await screen.findByText(/⟦Access Denied/);
    expect(textOutsideCatalog(denied.container)).toEqual([]);
    denied.unmount();

    roleState.sessionError = true;
    const session = renderPage();
    await screen.findByText(/⟦Could not read your session⟧/);
    expect(textOutsideCatalog(session.container)).toEqual([]);
    session.unmount();

    roleState.sessionError = false;
    roleState.isAdmin = true;
    roleState.loading = true;
    const loading = renderPage();
    await screen.findByText(/⟦Loading configuration prefix mappings/);
    expect(textOutsideCatalog(loading.container)).toEqual([]);
  });
});

describe('the Prefix Mappings info panel under fr-CA', () => {
  it('takes every text from the catalog', async () => {
    const { container } = renderWithIntl(<ToolsPanel />, FR_CA);
    await screen.findByText(/⟦Prefix Mappings and Tenants⟧/);
    // Setting names, values and commands named in the sentences stay as they are.
    const codes = ['clients/acme/', 'acme-*', 'TenantGrantSource', 'IdpClaim', 'Api', 'Manual', 'TenantIsolationMode'];
    const commands = ['idp-cli tenancy audit', 'idp-cli tenancy verify'];
    expect(textOutsideCatalog(container, { allowed: [...codes, ...commands] })).toEqual([]);
  });
});
