// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Add documents dialogs (by pattern, by zip upload, and the Matching Files list) under
 * `fr-CA`, from a fixture catalog: headers, labels, descriptions, placeholders, buttons, notes,
 * the zip picker and its structure notes, and every error and message the dialogs produce read
 * from the catalog, and none of the dialogs' English is left. The same messages under `en` equal
 * the literals they replaced, including the rich note and the number in the list header.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  addDocumentsToTestSet: 'addDocumentsToTestSet',
  addDocumentsToTestSetFromUpload: 'addDocumentsToTestSetFromUpload',
  listBucketFiles: 'listBucketFiles',
}));

import AddDocumentsModals from '../AddDocumentsModals';

const A = 'testStudio.addDocuments';
const FR = {
  [`${A}.patternHeader`]: 'Ajouter des documents à « {name} »',
  [`${A}.uploadHeader`]: 'Ajouter des documents à « {name} » depuis un téléversement',
  [`${A}.cancel`]: 'Annuler',
  [`${A}.addDocuments`]: 'Ajouter les documents',
  [`${A}.uploadAndAdd`]: 'Téléverser et ajouter les documents',
  [`${A}.sourceBucketLabel`]: 'Compartiment source',
  [`${A}.sourceBucketDescription`]: 'Choisissez le compartiment où chercher les fichiers',
  [`${A}.filePatternLabel`]: 'Modèle de fichier',
  [`${A}.filePatternDescriptionTestSet`]: 'Description du modèle (ensemble de test) : test-set-name/input/*',
  [`${A}.filePatternDescriptionInput`]: 'Description du modèle (entrée) : prefix*, folder-name/*',
  [`${A}.checkFiles`]: 'Vérifier les fichiers',
  [`${A}.modifiedAfterLabel`]: 'Modifié après',
  [`${A}.modifiedAfterDescription`]: 'Facultatif : ne garder que les fichiers modifiés pendant cette période',
  [`${A}.datePlaceholder`]: 'AAAA/MM/JJ',
  [`${A}.chooseDate`]: 'Choisir une date',
  [`${A}.chooseDateSelected`]: 'Choisir une date, la date choisie est {selectedDate}',
  [`${A}.unlabeledNote`]: 'Les fichiers sans données de référence sont ajoutés sans étiquette.',
  [`${A}.zipLabel`]: 'Fichier zip',
  [`${A}.zipDescription`]: 'Choisissez un fichier zip contenant les documents à ajouter',
  [`${A}.zipConstraint`]: 'Un seul fichier .zip',
  [`${A}.zipChoose`]: 'Choisir un fichier zip',
  [`${A}.zipDrop`]: 'Déposez un fichier zip à téléverser',
  [`${A}.zipRemove`]: 'Retirer le fichier {index}',
  'common.fileSize.mb': '{size} Mo',
  [`${A}.structureHeader`]: 'Voir la structure de fichiers requise',
  [`${A}.structureOptionalNote`]: '(facultatif : omettez-le pour ajouter des documents sans étiquette)',
  [`${A}.structureNote`]: 'Incluez un dossier <b>baseline/</b> pour apporter les étiquettes.',
  [`${A}.matchingFilesHeader`]: 'Fichiers correspondants ({count, number})',
  [`${A}.close`]: 'Fermer',
  [`${A}.noMatchingFiles`]: 'Aucun fichier correspondant',
  [`${A}.checkFailed`]: 'Échec de la vérification des fichiers : {error}',
  [`${A}.patternRequired`]: 'Le modèle de fichier est obligatoire',
  [`${A}.addNoData`]: 'Échec de l’ajout : aucune donnée renvoyée',
  [`${A}.addFailed`]: 'Échec de l’ajout des documents : {error}',
  [`${A}.addingPattern`]: 'Ajout des documents à l’ensemble de test « {name} »...',
  [`${A}.zipRequired`]: 'Le fichier zip est obligatoire',
  [`${A}.uploadUrlFailed`]: 'Impossible d’obtenir l’adresse de téléversement',
  [`${A}.uploadFailed`]: 'Échec du téléversement : {status} {statusText}',
  [`${A}.uploadingZip`]: 'Téléversement vers l’ensemble de test « {name} ». Le fichier zip est en cours de traitement.',
  [`${A}.zipTooLarge`]: 'La taille du fichier zip ({size} Go) dépasse la limite de 1 Go',
  'testStudio.patternPreview.filesToAdd': '{count, plural, one {# fichier} other {# fichiers}} à ajouter',
  'testStudio.modifiedAfter.invalidCustomDateTime': 'Entrez une vraie date et une heure au format HH:mm:ss.',
};

/** English texts of these dialogs: none may remain under fr-CA. */
const ENGLISH_LEFTOVERS = [
  'Cancel',
  'Source Bucket',
  'File Pattern',
  'Check Files',
  'Modified after',
  'Add Documents',
  'Zip File',
  'Choose zip file',
  'Single .zip file',
  'View required file structure',
  'Files without matching baseline data',
  'Drop a zip file',
];

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const target = { id: 'invoices', name: 'Invoices', filePattern: 'inv-*.pdf' };
const bodyText = (): string => document.body.textContent ?? '';
const expectNoEnglish = (): void => {
  for (const text of ENGLISH_LEFTOVERS) expect(bodyText()).not.toContain(text);
};
const renderFr = (ui: React.ReactElement) => renderWithIntl(ui, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });
const dialog = (props: Partial<React.ComponentProps<typeof AddDocumentsModals>>) => (
  <AddDocumentsModals testSet={target} mode="pattern" onDismiss={vi.fn()} onSubmitted={vi.fn()} {...props} />
);
const chooseZip = (file: File): void => {
  const input = createWrapper(document.body).findFileUpload()!.findNativeInput().getElement();
  fireEvent.change(input, { target: { files: [file] } });
};
const listing = (matches: string[]) =>
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query === 'listBucketFiles') return { data: { listBucketFiles: matches } };
    throw new Error(`unexpected ${query}`);
  });

describe('AddDocumentsModals under fr-CA, pattern dialog', () => {
  beforeEach(() => {
    graphql.mockReset();
  });

  it('reads the header, fields, descriptions, note and buttons from the catalog', async () => {
    renderFr(dialog({}));
    expect(await screen.findByText('Ajouter des documents à « Invoices »')).toBeInTheDocument();
    expect(screen.getByText('Compartiment source')).toBeInTheDocument();
    expect(screen.getByText('Choisissez le compartiment où chercher les fichiers')).toBeInTheDocument();
    expect(screen.getByText('Modèle de fichier')).toBeInTheDocument();
    expect(screen.getByText('Description du modèle (entrée) : prefix*, folder-name/*')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Vérifier les fichiers' })).toBeEnabled();
    expect(screen.getByText('Modifié après')).toBeInTheDocument();
    expect(screen.getByText('Facultatif : ne garder que les fichiers modifiés pendant cette période')).toBeInTheDocument();
    expect(screen.getByText('Les fichiers sans données de référence sont ajoutés sans étiquette.')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Annuler' }).length).toBeGreaterThan(0);
    expect(screen.getByRole('button', { name: 'Ajouter les documents' })).toBeDisabled();
    expect(screen.getByPlaceholderText('prefix*/*')).toBeInTheDocument();
    expectNoEnglish();
  });

  it('switches to the Test Set Bucket description and placeholder', async () => {
    renderFr(dialog({ testSet: { id: 'invoices', name: 'Invoices' } }));
    await screen.findByText('Compartiment source');
    const source = createWrapper(document.body).findModal()!.findContent().findSelect()!;
    source.openDropdown();
    source.selectOptionByValue('testset');
    expect(await screen.findByText('Description du modèle (ensemble de test) : test-set-name/input/*')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('test-set-prefix*/input/*')).toBeInTheDocument();
    expect(screen.queryByText('Modifié après')).toBeNull();
  });

  it('reads the custom date field placeholders and the calendar label from the catalog', async () => {
    renderFr(dialog({}));
    await screen.findByText('Modifié après');
    const filter = createWrapper(document.body).findModal()!.findContent().findAllSelects()[1];
    filter.openDropdown();
    filter.selectOptionByValue('custom');
    expect(await screen.findByPlaceholderText('AAAA/MM/JJ')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('HH:mm:ss')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Choisir une date' })).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('AAAA/MM/JJ'), { target: { value: '2026/01/02' } });
    expect(await screen.findByRole('button', { name: /^Choisir une date, la date choisie est .*2026/ })).toBeInTheDocument();
  });

  it('shows the Matching Files list in French, with a plural count and the number in the header', async () => {
    listing(['inv-1.pdf', 'inv-2.pdf']);
    renderFr(dialog({}));
    fireEvent.click(await screen.findByRole('button', { name: 'Vérifier les fichiers' }));
    expect(await screen.findByText('Fichiers correspondants (2)')).toBeInTheDocument();
    expect(await screen.findByText('2 fichiers à ajouter')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Fermer' })).toBeInTheDocument();
  });

  it('says in French when nothing matched', async () => {
    listing([]);
    renderFr(dialog({}));
    fireEvent.click(await screen.findByRole('button', { name: 'Vérifier les fichiers' }));
    expect(await screen.findByText('Aucun fichier correspondant')).toBeInTheDocument();
    expect(screen.getByText('Fichiers correspondants (0)')).toBeInTheDocument();
  });

  it('shows a failed check in French and keeps the server text', async () => {
    graphql.mockRejectedValue(new Error('throttled'));
    renderFr(dialog({}));
    fireEvent.click(await screen.findByRole('button', { name: 'Vérifier les fichiers' }));
    expect(await screen.findByText('Échec de la vérification des fichiers : throttled')).toBeInTheDocument();
  });

  it('reports the submission and a failed add in French', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === 'listBucketFiles') return { data: { listBucketFiles: ['inv-1.pdf'] } };
      return { data: { addDocumentsToTestSet: { id: 'invoices', fileCount: 1 } } };
    });
    const onSubmitted = vi.fn();
    renderFr(dialog({ onSubmitted }));
    fireEvent.click(await screen.findByRole('button', { name: 'Vérifier les fichiers' }));
    await screen.findByText('1 fichier à ajouter');
    fireEvent.click(screen.getByRole('button', { name: 'Fermer' }));
    fireEvent.click(screen.getByRole('button', { name: 'Ajouter les documents' }));
    await waitFor(() => expect(onSubmitted).toHaveBeenCalledTimes(1));
    expect(onSubmitted.mock.calls[0][0].message).toBe('Ajout des documents à l’ensemble de test « Invoices »...');
  });

  it('shows the add failure and the no-data failure in French', async () => {
    let failure: 'server' | 'empty' = 'server';
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === 'listBucketFiles') return { data: { listBucketFiles: ['inv-1.pdf'] } };
      if (failure === 'server') throw new Error('is not in COMPLETED status');
      return { data: { addDocumentsToTestSet: null } };
    });
    renderFr(dialog({}));
    fireEvent.click(await screen.findByRole('button', { name: 'Vérifier les fichiers' }));
    await screen.findByText('1 fichier à ajouter');
    fireEvent.click(screen.getAllByRole('button', { name: 'Fermer' })[0]);
    fireEvent.click(screen.getByRole('button', { name: 'Ajouter les documents' }));
    expect(await screen.findByText('Échec de l’ajout des documents : is not in COMPLETED status')).toBeInTheDocument();
    failure = 'empty';
    fireEvent.click(screen.getByRole('button', { name: 'Ajouter les documents' }));
    expect(await screen.findByText('Échec de l’ajout : aucune donnée renvoyée')).toBeInTheDocument();
  });

  it('disables Add once the pattern is emptied after a check', async () => {
    listing(['inv-1.pdf']);
    renderFr(dialog({}));
    fireEvent.click(await screen.findByRole('button', { name: 'Vérifier les fichiers' }));
    await screen.findByText('1 fichier à ajouter');
    fireEvent.click(screen.getAllByRole('button', { name: 'Fermer' })[0]);
    // A cleared pattern forgets the check, so Add is disabled: the message is for a submit that skips the button.
    fireEvent.change(screen.getByDisplayValue('inv-*.pdf'), { target: { value: '' } });
    expect(screen.getByRole('button', { name: 'Ajouter les documents' })).toBeDisabled();
  });
});

describe('AddDocumentsModals under fr-CA, zip dialog', () => {
  const realFetch = globalThis.fetch;
  const fetchMock = vi.fn();
  beforeEach(() => {
    graphql.mockReset();
    fetchMock.mockReset();
    globalThis.fetch = fetchMock as unknown as typeof fetch;
  });
  afterEach(() => {
    globalThis.fetch = realFetch;
    localStorage.clear();
  });

  it('reads the header, labels, picker, structure notes and buttons from the catalog', async () => {
    renderFr(dialog({ mode: 'upload' }));
    expect(await screen.findByText('Ajouter des documents à « Invoices » depuis un téléversement')).toBeInTheDocument();
    expect(screen.getByText('Fichier zip')).toBeInTheDocument();
    expect(screen.getByText('Choisissez un fichier zip contenant les documents à ajouter')).toBeInTheDocument();
    expect(screen.getAllByText('Choisir un fichier zip').length).toBeGreaterThan(0);
    expect(screen.getByText('Un seul fichier .zip')).toBeInTheDocument();
    expect(screen.getByText('Voir la structure de fichiers requise')).toBeInTheDocument();
    // The drawing keeps its file names and takes the optional note from the catalog.
    const drawing = document.querySelector('pre')!.textContent!;
    // The note has a line of its own under baseline/, so a longer translation does not run out of the box.
    expect(drawing).toContain(
      '└── baseline/\n        (facultatif : omettez-le pour ajouter des documents sans étiquette)\n        ├── document1.pdf/',
    );
    expect(drawing).toContain('document1.pdf');
    expect(screen.getByText(/Incluez un dossier/)).toBeInTheDocument();
    expect(document.querySelector('b')!.textContent).toBe('baseline/');
    expect(screen.getByRole('button', { name: 'Téléverser et ajouter les documents' })).toBeDisabled();
    expectNoEnglish();
  });

  it('shows the chosen zip’s size in French', async () => {
    renderFr(dialog({ mode: 'upload' }));
    await screen.findByText('Fichier zip');
    chooseZip(new File([new Uint8Array(1_500_000)], 'documents.zip', { type: 'application/zip' }));
    const token = createWrapper(document.body).findFileUpload()!.findFileToken(1)!.getElement().textContent;
    expect(token).toContain('documents.zip');
    expect(token).toContain('1,50 Mo');
    expect(token).not.toContain('MB');
  });

  it('uploads the chosen zip and reports it in French', async () => {
    graphql.mockResolvedValue({
      data: { addDocumentsToTestSetFromUpload: { presignedUrl: JSON.stringify({ url: 'https://bucket.example/', fields: { key: 'k' } }) } },
    });
    fetchMock.mockResolvedValue({ ok: true, status: 204, statusText: 'No Content' });
    const onSubmitted = vi.fn();
    renderFr(dialog({ mode: 'upload', onSubmitted }));
    await screen.findByText('Fichier zip');
    chooseZip(new File([new Uint8Array([1, 2, 3])], 'more.zip', { type: 'application/zip' }));
    const submit = screen.getByRole('button', { name: 'Téléverser et ajouter les documents' });
    expect(submit).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Retirer le fichier 1' })).toBeInTheDocument();
    fireEvent.click(submit);
    await waitFor(() => expect(onSubmitted).toHaveBeenCalledTimes(1));
    expect(onSubmitted.mock.calls[0][0].message).toBe(
      'Téléversement vers l’ensemble de test « Invoices ». Le fichier zip est en cours de traitement.',
    );
  });

  it('refuses an oversize zip with the French message and clears the choice', async () => {
    renderFr(dialog({ mode: 'upload' }));
    await screen.findByText('Fichier zip');
    const big = new File([], 'huge.zip');
    Object.defineProperty(big, 'size', { value: 1073741825 });
    chooseZip(big);
    expect(await screen.findByText('La taille du fichier zip (1,00 Go) dépasse la limite de 1 Go')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Téléverser et ajouter les documents' })).toBeDisabled();
    expect(graphql).not.toHaveBeenCalled();
  });

  it('shows a refused upload in French, with the status from the server', async () => {
    graphql.mockResolvedValue({
      data: { addDocumentsToTestSetFromUpload: { presignedUrl: JSON.stringify({ url: 'https://bucket.example/', fields: {} }) } },
    });
    fetchMock.mockResolvedValue({ ok: false, status: 403, statusText: 'Forbidden' });
    renderFr(dialog({ mode: 'upload' }));
    await screen.findByText('Fichier zip');
    chooseZip(new File([new Uint8Array([1])], 'a.zip'));
    fireEvent.click(screen.getByRole('button', { name: 'Téléverser et ajouter les documents' }));
    expect(await screen.findByText('Échec de l’ajout des documents : Échec du téléversement : 403 Forbidden')).toBeInTheDocument();
  });

  it('says in French when the server gave no upload address', async () => {
    graphql.mockResolvedValue({ data: { addDocumentsToTestSetFromUpload: null } });
    renderFr(dialog({ mode: 'upload' }));
    await screen.findByText('Fichier zip');
    chooseZip(new File([new Uint8Array([1])], 'a.zip'));
    fireEvent.click(screen.getByRole('button', { name: 'Téléverser et ajouter les documents' }));
    expect(await screen.findByText('Échec de l’ajout des documents : Impossible d’obtenir l’adresse de téléversement')).toBeInTheDocument();
  });
});

describe('AddDocumentsModals English for the same messages', () => {
  beforeEach(() => {
    graphql.mockReset();
  });

  it('keeps the literals it replaced: rich note, tree note, list header, calendar label, zip size error', async () => {
    render(dialog({ mode: 'upload' }), { wrapper: English });
    expect(document.querySelector('pre')!.textContent).toContain(
      // The note sits on its own line under baseline/ (review C5); the file names are unchanged.
      '└── baseline/\n        (optional — omit to add unlabeled documents)\n        ├── document1.pdf/',
    );
    expect(document.querySelector('b')!.parentElement!.textContent).toBe(
      'Include a baseline/ folder to bring labels with the documents; a zip with only input/ adds unlabeled documents, which you can draft-label afterwards. When baseline/ is present, every document must have a folder of the same name.',
    );
    expect(screen.getAllByText('Choose zip file').length).toBeGreaterThan(0);
    expect(screen.getByText('Single .zip file')).toBeInTheDocument();
    const big = new File([], 'huge.zip');
    Object.defineProperty(big, 'size', { value: 1073741825 });
    chooseZip(big);
    expect(await screen.findByText('Zip file size (1.00 GB) exceeds maximum limit of 1 GB')).toBeInTheDocument();
  });

  it('keeps the calendar label, date placeholder and Matching Files header', async () => {
    listing(['inv-1.pdf', 'inv-2.pdf']);
    render(dialog({}), { wrapper: English });
    const filter = createWrapper(document.body).findModal()!.findContent().findAllSelects()[1];
    filter.openDropdown();
    filter.selectOptionByValue('custom');
    expect(await screen.findByPlaceholderText('YYYY/MM/DD')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('HH:mm:ss')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Choose date' })).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText('YYYY/MM/DD'), { target: { value: '2026/01/02' } });
    expect(await screen.findByRole('button', { name: /^Choose date, selected date is .*2026/ })).toBeInTheDocument();
    filter.openDropdown();
    filter.selectOptionByValue('');
    fireEvent.click(screen.getByRole('button', { name: 'Check Files' }));
    expect(await screen.findByText('Matching Files (2)')).toBeInTheDocument();
  });

  it('keeps the upload failure texts', async () => {
    const realFetch = globalThis.fetch;
    graphql.mockResolvedValue({
      data: { addDocumentsToTestSetFromUpload: { presignedUrl: JSON.stringify({ url: 'https://bucket.example/', fields: {} }) } },
    });
    globalThis.fetch = vi.fn().mockResolvedValue({ ok: false, status: 403, statusText: 'Forbidden' }) as unknown as typeof fetch;
    try {
      render(dialog({ mode: 'upload' }), { wrapper: English });
      chooseZip(new File([new Uint8Array([1])], 'a.zip'));
      fireEvent.click(screen.getByRole('button', { name: 'Upload and Add Documents' }));
      expect(await screen.findByText('Failed to add documents: Upload failed: 403 Forbidden')).toBeInTheDocument();
    } finally {
      globalThis.fetch = realFetch;
    }
  });
});
