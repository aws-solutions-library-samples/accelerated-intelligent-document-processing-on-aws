// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Generate draft labels dialog under `fr-CA`, rendered from the marked catalog: every text
 * it shows comes from the catalog, apart from fixture data, `Intl`-formatted percentages,
 * Cloudscape's French built-ins and the label-source badges `components/common/labels.ts`
 * still holds in English (the lead converts that file). Checked for a set larger than one
 * page, a set shown whole with protected documents, a set with nothing to label, the replace
 * warning, the chosen-documents table with its selection count, its load error and its
 * refused page token, and the configuration profile list with its active profile.
 */
import React from 'react';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const graphql = vi.hoisted(() => vi.fn());
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({ getConfigVersions: 'getConfigVersions', getTestSetDocuments: 'getTestSetDocuments' }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: true }) }));
// The revision picker is ConfigRevisionSelector's own screen (components/common), not this dialog's.
vi.mock('../../common/ConfigRevisionSelector', () => ({ default: () => null }));

import GenerateDraftLabelsModal from '../GenerateDraftLabelsModal';

const doc = (objectKey: string, labelSource: string | null, minConfidence: number | null = null) => ({
  objectKey,
  inputKey: `ts1/input/${objectKey}`,
  sections: [],
  labelSource,
  minConfidence,
  confidenceThreshold: 0.8,
});
const DOCS = [doc('fresh.pdf', null), doc('draft.pdf', 'draft-machine', 0.61), doc('reviewed.pdf', 'reviewed-human', 0.95)];
const PROFILES = [
  { versionName: 'default', isActive: true, description: 'The default profile' },
  { versionName: 'lending', isActive: false, description: 'Loan packets' },
];

const server = { documents: DOCS as unknown[], nextToken: 'token-1' as string | null, failDocs: false, refuseToken: false };

const route = (args: { query: string; variables?: { nextToken?: string } }) => {
  if (args.query === 'getConfigVersions') return Promise.resolve({ data: { getConfigVersions: { versions: PROFILES } } });
  if (server.failDocs) return Promise.reject(new Error('network'));
  if (args.variables?.nextToken && server.refuseToken)
    return Promise.reject({ errors: [{ message: 'BAD_CURSOR: nextToken is not valid', errorType: 'BadRequest' }] });
  return Promise.resolve({ data: { getTestSetDocuments: { documents: server.documents, nextToken: server.nextToken } } });
};

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const ALLOWED = [
  'ts1',
  ...DOCS.map((d) => d.objectKey),
  ...PROFILES.flatMap((p) => [p.versionName, p.description]),
  // Label-source badges from components/common/labels.ts, English until the lead converts it.
  'Draft (machine)',
  'Reviewed',
  // Cloudscape's French built-ins: the modal close button, the Alert icons and dismiss
  // button, the pagination, the table's selection controls and the Select's own labels.
  'Fermer le modal',
  'Informations',
  'Avertissement',
  'Erreur',
  "Ignorer l'alerte",
  'Page précédente',
  'Page suivante',
  'Page\u00a01 de toutes les pages',
  'Page\u00a02 de toutes les pages',
];

const percent = (v: number) =>
  new Intl.NumberFormat('fr-CA', { style: 'percent', minimumFractionDigits: 1, maximumFractionDigits: 1 }).format(v);

const renderDialog = async (setTotalCount: number) => {
  const view = renderWithIntl(
    <GenerateDraftLabelsModal visible testSetId="ts1" setTotalCount={setTotalCount} onDismiss={vi.fn()} onSubmit={vi.fn()} />,
    FR_CA,
  );
  await screen.findByText(/⟦Generate draft labels⟧/);
  await waitFor(() => expect(graphql).toHaveBeenCalledWith(expect.objectContaining({ query: 'getTestSetDocuments' })));
  return view;
};

const outside = (allowed: readonly string[] = []) =>
  textOutsideCatalog(document.body, { allowed: [...ALLOWED, percent(0.61), percent(0.95), ...allowed], attributes: ['aria-label'] });

beforeEach(() => {
  graphql.mockReset();
  graphql.mockImplementation(route);
  Object.assign(server, { documents: DOCS, nextToken: 'token-1', failDocs: false, refuseToken: false });
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Generate draft labels dialog under fr-CA', () => {
  it('takes the dialog for a set larger than one page from the catalog', async () => {
    await renderDialog(100);
    await screen.findByText(/⟦Label every document that needs it⟧/);
    expect(screen.getByText(/⟦Extract labels for every document in the set that needs them \(of ⟧100⟦\)⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦Documents already carrying reviewed or uploaded ground truth/)).toBeInTheDocument();
    expect(screen.getByText(/⟦ documents⟧/)).toBeInTheDocument();
    expect(outside()).toEqual([]);
  });

  it('takes the counts of a set shown whole, the skip note and the replace warning from the catalog', async () => {
    server.nextToken = null;
    await renderDialog(3);
    await screen.findByText(/⟦\) — skipping ⟧1⟦ with existing ground truth⟧/);
    expect(screen.getByText(/⟦Label ⟧2⟦ documents⟧/)).toBeInTheDocument();
    expect(screen.getByText(/1⟦ document will have its draft labels replaced⟧/)).toBeInTheDocument();
    expect(outside()).toEqual([]);
  });

  it('takes the nothing-to-label state from the catalog', async () => {
    server.documents = [doc('reviewed.pdf', 'reviewed-human')];
    server.nextToken = null;
    await renderDialog(1);
    await screen.findByText(/⟦Every document already has ground truth⟧/);
    expect(screen.getByText(/⟦Nothing to label⟧/)).toBeInTheDocument();
    expect(outside()).toEqual([]);
  });

  it('takes the chosen-documents table, its notes and its selection count from the catalog', async () => {
    await renderDialog(100);
    fireEvent.click(screen.getByRole('checkbox', { name: /⟦Extract labels for every document/ }));
    await screen.findByText('fresh.pdf');
    expect(screen.getByText(/⟦Ground truth — not replaceable⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦Will be replaced⟧/)).toBeInTheDocument();
    const table = createWrapper(document.body).findTable()!;
    act(() => table.findRowSelectionArea(1)!.click());
    await screen.findByText(/⟦ selected across all pages\. Paging keeps your selection\.⟧/);
    expect(screen.getByText(/⟦Label ⟧1⟦ document⟧/)).toBeInTheDocument();
    expect(outside()).toEqual([]);
  });

  it('takes the empty table and the load error from the catalog', async () => {
    server.documents = [];
    server.nextToken = null;
    await renderDialog(0);
    fireEvent.click(screen.getByRole('checkbox', { name: /⟦Extract labels for every document/ }));
    await screen.findByText(/⟦No documents\.⟧/);
    expect(outside()).toEqual([]);
  });

  it('takes the document load error from the catalog', async () => {
    server.failDocs = true;
    await renderDialog(100);
    fireEvent.click(screen.getByRole('checkbox', { name: /⟦Extract labels for every document/ }));
    await screen.findByText(/⟦Could not load documents\. Close and reopen the dialog to retry\.⟧/);
    expect(outside()).toEqual([]);
  });

  it('takes the refused page token notice from the catalog', async () => {
    server.refuseToken = true;
    await renderDialog(100);
    fireEvent.click(screen.getByRole('checkbox', { name: /⟦Extract labels for every document/ }));
    await screen.findByText('fresh.pdf');
    act(() => createWrapper(document.body).findTable()!.findPagination()!.findPageNumberByIndex(2)!.click());
    await screen.findByText(/⟦The rest of this list can no longer be loaded/);
    expect(outside()).toEqual([]);
  });

  it('takes the configuration profile list and its active note from the catalog', async () => {
    await renderDialog(100);
    const select = createWrapper(document.body).findSelect()!;
    await waitFor(() => {
      select.openDropdown();
      expect(select.findDropdown().findOptionByValue('lending')).not.toBeNull();
    });
    expect(screen.getAllByText(/⟦Active configuration⟧/).length).toBeGreaterThan(0);
    expect(screen.getByText(/⟦active⟧/)).toBeInTheDocument();
    expect(outside()).toEqual([]);
  });

  it('takes the loading state of the profile list from the catalog', async () => {
    graphql.mockImplementation((args: { query: string }) =>
      args.query === 'getConfigVersions' ? new Promise(() => undefined) : route(args),
    );
    await renderDialog(100);
    await screen.findByText(/⟦Loading configuration profiles…⟧/);
    expect(outside()).toEqual([]);
  });
});
