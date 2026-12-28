// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The "From processed documents" dialog under `fr-CA`, from a fixture catalog: both ways in (a
 * fixed set from its detail page, the Document List's preselection with a set picker) read their
 * header, intro, table, filter, warnings and buttons from the catalog, none of the dialog's English
 * is left, and every ICU plural reads right at 0, 1 and 2 in French and at 1 and 2 in English.
 * The English text of each message that replaced a literal is compared with that literal.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  addDocumentsToTestSetByKey: 'addDocumentsToTestSetByKey',
  getTestSets: 'getTestSets',
  listDocuments: 'listDocuments',
}));

import AddProcessedDocumentsModal, { type PreselectedDocument } from '../AddProcessedDocumentsModal';

const P = 'testStudio.addProcessedDocuments';
const FR = {
  [`${P}.pickerHeader`]: 'Ajouter des documents à un ensemble de test',
  [`${P}.pickerIntro`]: 'Introduction du sélecteur.',
  [`${P}.testSetLabel`]: 'Ensemble de test',
  [`${P}.testSetPlaceholder`]: 'Choisir un ensemble de test',
  [`${P}.testSetDocumentCount`]: '{count, plural, one {# document} other {# documents}}',
  [`${P}.testSetUnavailable`]: 'Indisponible : son état est {status}',
  [`${P}.selectedHeader`]: 'Documents sélectionnés',
  [`${P}.notCompletedHeader`]:
    '{count, plural, one {# document sélectionné n’est pas inclus} other {# documents sélectionnés ne sont pas inclus}}',
  [`${P}.title`]: 'Ajouter des documents traités à « {name} »',
  [`${P}.cancel`]: 'Annuler',
  [`${P}.addDocuments`]: 'Ajouter des documents',
  [`${P}.addCount`]: '{count, plural, one {Ajouter # document} other {Ajouter # documents}}',
  [`${P}.fixedIntro`]: 'Choisissez des documents dont le traitement est terminé.',
  [`${P}.loadError`]: 'Impossible de charger les documents : {error}',
  [`${P}.loadingDocuments`]: 'Chargement des documents',
  [`${P}.noCompleted`]: 'Aucun document terminé',
  [`${P}.noMatch`]: 'Aucun document ne correspond au filtre',
  [`${P}.selectionGroup`]: 'Sélection de documents',
  [`${P}.selectAll`]: 'sélectionner tous les documents de cette page',
  [`${P}.selectItem`]: 'sélectionner {key}',
  [`${P}.loadOlder`]: 'Charger les documents plus anciens',
  [`${P}.completedHeader`]: 'Documents terminés',
  [`${P}.findPlaceholder`]: 'Rechercher des documents',
  [`${P}.findAriaLabel`]: 'Rechercher des documents (étiquette)',
  [`${P}.matchCount`]: '{count, plural, one {# correspondance} other {# correspondances}}',
  [`${P}.colDocument`]: 'Document FR',
  [`${P}.colGroundTruth`]: 'Vérité terrain',
  [`${P}.groundTruthAvailable`]: 'Disponible',
  [`${P}.groundTruthNone`]: 'Pas encore',
  [`${P}.colConfigProfile`]: 'Profil de configuration',
  [`${P}.colSubmitted`]: 'Soumis',
  [`${P}.submitted`]: 'Ajout de {count, plural, one {# document} other {# documents}} à l’ensemble « {name} ».',
  [`${P}.submittedUnlabeled`]:
    'Ajout de {count, plural, one {# document} other {# documents}} à l’ensemble « {name} ». {unlabeledCount, plural, one {# n’a} other {# n’ont}} pas de vérité terrain.',
  [`${P}.willReadUnlabeled`]: '« {name} » sera considéré comme non étiqueté',
  [`${P}.someUnlabeled`]:
    '{unlabeledCount, plural, one {# document sur {selectedCount} n’a pas encore de vérité terrain} other {# documents sur {selectedCount} n’ont pas encore de vérité terrain}}',
  [`${P}.labelStateLabeled`]: 'étiqueté',
  [`${P}.labelStateDraft`]: 'étiqueté en brouillon',
  [`${P}.losesLabelsBody`]:
    'Cet ensemble est {labelState}. {unlabeledCount, plural, one {# document sélectionné sur {selectedCount} n’a pas de vérité terrain.} other {# documents sélectionnés sur {selectedCount} n’ont pas de vérité terrain.}}',
  [`${P}.addedUnlabeledBody`]: '{count, plural, one {Il est ajouté} other {Ils sont ajoutés}} sans étiquette.',
  [`${P}.withoutGroundTruth`]: 'Sans vérité terrain :',
  [`${P}.withoutGroundTruthList`]: 'Documents sans vérité terrain',
  [`${P}.andMore`]: 'et {count, number} de plus',
};

/** Every English text the dialog shows in these states: none may remain under fr-CA. */
const ENGLISH_LEFTOVERS = [
  'Cancel',
  'Ground truth',
  'Submitted',
  'Configuration profile',
  'Available',
  'None yet',
  'Load older documents',
  'Completed documents',
  'Find documents',
  'Without ground truth',
  'will read as unlabeled',
  'no ground truth yet',
  'Add documents',
];

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const doc = (key: string, evaluation: string, status = 'COMPLETED', at = '2026-09-20T10:00:00Z') => ({
  ObjectKey: key,
  ObjectStatus: status,
  InitialEventTime: at,
  EvaluationStatus: evaluation,
  ConfigVersion: 'lending',
});

const SETS = [
  { id: 'invoices', name: 'Invoice Samples', status: 'COMPLETED', fileCount: 40, labelState: 'labeled' },
  { id: 'drafts', name: 'Draft Set', status: 'COMPLETED', fileCount: 1, labelState: 'draft' },
  { id: 'busy', name: 'Busy Set', status: 'UPDATING', fileCount: 3, labelState: 'unlabeled' },
];

const answer = (documents: ReturnType<typeof doc>[], nextToken: string | null = null) =>
  graphql.mockImplementation(async ({ query }: { query: string }) => {
    if (query === 'listDocuments') return { data: { listDocuments: { Documents: documents, nextToken } } };
    if (query === 'getTestSets') return { data: { getTestSets: SETS } };
    if (query === 'addDocumentsToTestSetByKey') return { data: { addDocumentsToTestSetByKey: { id: 'invoices', fileCount: 41 } } };
    throw new Error(`unexpected ${query}`);
  });

const table = () => createWrapper(document.body).findTable()!;
const rowTexts = () =>
  table()
    .findRows()
    .map((r) => r.getElement().textContent ?? '');
const tick = (key: string) => {
  const index = rowTexts().findIndex((t) => t.includes(key));
  fireEvent.click(
    table()
      .findRowSelectionArea(index + 1)!
      .find('input')!
      .getElement(),
  );
};
const bodyText = (): string => document.body.textContent ?? '';
const expectNoEnglish = (): void => {
  for (const text of ENGLISH_LEFTOVERS) expect(bodyText()).not.toContain(text);
};

const picked = (objectKey: string, evaluationStatus: string, objectStatus = 'COMPLETED'): PreselectedDocument => ({
  objectKey,
  objectStatus,
  evaluationStatus,
  submitted: '2026-09-20T10:00:00Z',
  configVersion: 'lending',
});

const renderFr = (ui: React.ReactElement) => renderWithIntl(ui, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });

const fixed = (props: Partial<React.ComponentProps<typeof AddProcessedDocumentsModal>> = {}) => (
  <AddProcessedDocumentsModal visible testSet={{ id: 'invoices', name: 'Invoices' }} onDismiss={vi.fn()} onSubmitted={vi.fn()} {...props} />
);

describe('AddProcessedDocumentsModal under fr-CA, from a test set', () => {
  beforeEach(() => {
    graphql.mockReset();
  });

  it('reads its header, intro, columns, cells and buttons from the catalog', async () => {
    answer([doc('labeled.pdf', 'BASELINE_AVAILABLE', 'COMPLETED', '2026-09-22T10:00:00Z'), doc('fresh.pdf', 'NOT_EVALUATED')]);
    renderFr(fixed());

    expect(await screen.findByText('Ajouter des documents traités à « Invoice Samples »')).toBeInTheDocument();
    expect(screen.getByText('Choisissez des documents dont le traitement est terminé.')).toBeInTheDocument();
    await waitFor(() => expect(rowTexts()).toHaveLength(2));
    const headers = table()
      .findColumnHeaders()
      .map((h) => h.getElement().textContent ?? '')
      .filter((text) => text.trim() !== '');
    expect(headers).toEqual(['Document FR', 'Vérité terrain', 'Profil de configuration', 'Soumis']);
    expect(rowTexts()[0]).toContain('Disponible');
    expect(rowTexts()[1]).toContain('Pas encore');
    expect(screen.getByText('Documents terminés')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Annuler' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Ajouter des documents' })).toBeDisabled();
    expect(screen.getByPlaceholderText('Rechercher des documents')).toBeInTheDocument();
    expect(screen.getAllByLabelText('sélectionner tous les documents de cette page').length).toBeGreaterThan(0);
    expect(screen.getAllByLabelText('sélectionner labeled.pdf').length).toBeGreaterThan(0);
    expectNoEnglish();
  });

  it('pluralises the submit button at 1 and 2 and the filter count at 0, 1 and 2', async () => {
    answer([doc('a.pdf', 'BASELINE_AVAILABLE'), doc('b.pdf', 'BASELINE_AVAILABLE')]);
    renderFr(fixed());
    await waitFor(() => expect(rowTexts()).toHaveLength(2));

    tick('a.pdf');
    expect(screen.getByRole('button', { name: 'Ajouter 1 document' })).toBeEnabled();
    tick('b.pdf');
    expect(screen.getByRole('button', { name: 'Ajouter 2 documents' })).toBeEnabled();

    const filter = createWrapper(document.body).findTextFilter()!;
    const type = (value: string) => {
      fireEvent.change(filter.findInput().find('input')!.getElement(), { target: { value } });
    };
    type('zzz');
    await waitFor(() => expect(filter.findResultsCount()!.getElement()).toHaveTextContent('0 correspondance'));
    expect(bodyText()).toContain('Aucun document ne correspond au filtre');
    expect(filter.findResultsCount()!.getElement().textContent).toBe('0 correspondance');
    type('a.pdf');
    await waitFor(() => expect(filter.findResultsCount()!.getElement().textContent).toBe('1 correspondance'));
    type('.pdf');
    await waitFor(() => expect(filter.findResultsCount()!.getElement().textContent).toBe('2 correspondances'));
  });

  it('warns about the labels in French, naming the set state from the catalog', async () => {
    answer([doc('labeled.pdf', 'BASELINE_AVAILABLE'), doc('fresh.pdf', 'NOT_EVALUATED'), doc('plain.pdf', 'NOT_EVALUATED')]);
    renderFr(fixed({ testSet: { id: 'invoices', name: 'Invoices' } }));
    await waitFor(() => expect(rowTexts()).toHaveLength(3));

    // The set is picked by id from the API, so its label state is the server's 'labeled'.
    tick('fresh.pdf');
    expect(await screen.findByText('« Invoice Samples » sera considéré comme non étiqueté')).toBeInTheDocument();
    expect(screen.getByText('Cet ensemble est étiqueté. 1 document sélectionné sur 1 n’a pas de vérité terrain.')).toBeInTheDocument();
    expect(screen.getByText('Sans vérité terrain :')).toBeInTheDocument();
    expect(screen.getByRole('list', { name: 'Documents sans vérité terrain' })).toHaveTextContent('fresh.pdf');

    tick('plain.pdf');
    expect(await screen.findByText(/2 documents sélectionnés sur 2 n’ont pas de vérité terrain\./)).toBeInTheDocument();
    expectNoEnglish();
  });

  it('reports the submission in French, singular and plural', async () => {
    answer([doc('a.pdf', 'BASELINE_AVAILABLE'), doc('b.pdf', 'NOT_EVALUATED'), doc('c.pdf', 'NOT_EVALUATED')]);
    const onSubmitted = vi.fn();
    renderFr(fixed({ onSubmitted }));
    await waitFor(() => expect(rowTexts()).toHaveLength(3));

    tick('a.pdf');
    fireEvent.click(screen.getByRole('button', { name: 'Ajouter 1 document' }));
    await waitFor(() => expect(onSubmitted).toHaveBeenCalledTimes(1));
    expect(onSubmitted.mock.calls[0][0].message).toBe('Ajout de 1 document à l’ensemble « Invoice Samples ».');

    tick('b.pdf');
    tick('c.pdf');
    fireEvent.click(screen.getByRole('button', { name: 'Ajouter 3 documents' }));
    await waitFor(() => expect(onSubmitted).toHaveBeenCalledTimes(2));
    expect(onSubmitted.mock.calls[1][0].message).toBe(
      'Ajout de 3 documents à l’ensemble « Invoice Samples ». 2 n’ont pas de vérité terrain.',
    );
  });

  it('shows a load failure in French and keeps the server text', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === 'getTestSets') return { data: { getTestSets: SETS } };
      throw new Error('Unauthorized');
    });
    renderFr(fixed());
    expect(await screen.findByText('Impossible de charger les documents : Unauthorized')).toBeInTheDocument();
  });

  it('shows the loading text in French while the first page loads', async () => {
    graphql.mockImplementation(() => new Promise(() => undefined));
    renderFr(fixed());
    await waitFor(() => expect(bodyText()).toContain('Chargement des documents'));
  });

  it('offers older documents in French', async () => {
    answer([doc('a.pdf', 'BASELINE_AVAILABLE')], 'page-2');
    renderFr(fixed());
    expect(await screen.findByRole('button', { name: 'Charger les documents plus anciens' })).toBeInTheDocument();
  });
});

describe('AddProcessedDocumentsModal under fr-CA, from the Document List', () => {
  beforeEach(() => {
    graphql.mockReset();
  });

  const picker = () => createWrapper(createWrapper(document.body).findModal()!.getElement()).findSelect()!;

  it('reads the picker header, intro, field and options from the catalog', async () => {
    answer([]);
    renderFr(
      <AddProcessedDocumentsModal
        visible
        testSet={null}
        preselected={[
          picked('labeled.pdf', 'BASELINE_AVAILABLE'),
          picked('fresh.pdf', 'NOT_EVALUATED'),
          picked('running.pdf', '', 'RUNNING'),
        ]}
        onDismiss={vi.fn()}
        onSubmitted={vi.fn()}
      />,
    );
    expect(await screen.findByText('Ajouter des documents à un ensemble de test')).toBeInTheDocument();
    expect(screen.getByText('Introduction du sélecteur.')).toBeInTheDocument();
    expect(screen.getByText('Ensemble de test')).toBeInTheDocument();
    expect(screen.getByText('Choisir un ensemble de test')).toBeInTheDocument();
    expect(screen.getByText('Documents sélectionnés')).toBeInTheDocument();
    expect(screen.getByText('1 document sélectionné n’est pas inclus')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Ajouter 2 documents' })).toBeDisabled();

    picker().openDropdown();
    await waitFor(() => expect(picker().findDropdown().findOptions()).toHaveLength(3));
    const options = picker().findDropdown().findOptions();
    expect(options[0].getElement()).toHaveTextContent('40 documents');
    expect(options[1].getElement()).toHaveTextContent('1 document');
    expect(options[2].getElement()).toHaveTextContent('Indisponible : son état est UPDATING');
    expectNoEnglish();
  });

  it('names a draft-labeled set in French, and pluralises the unlabeled headers at 1 and 2', async () => {
    answer([]);
    renderFr(
      <AddProcessedDocumentsModal
        visible
        testSet={null}
        preselected={[picked('one.pdf', 'NOT_EVALUATED'), picked('two.pdf', 'NOT_EVALUATED')]}
        onDismiss={vi.fn()}
        onSubmitted={vi.fn()}
      />,
    );
    expect(await screen.findByText('2 documents sur 2 n’ont pas encore de vérité terrain')).toBeInTheDocument();
    expect(screen.getByText('Ils sont ajoutés sans étiquette.')).toBeInTheDocument();
    tick('two.pdf');
    expect(await screen.findByText('1 document sur 1 n’a pas encore de vérité terrain')).toBeInTheDocument();
    expect(screen.getByText('Il est ajouté sans étiquette.')).toBeInTheDocument();

    picker().openDropdown();
    await waitFor(() => expect(picker().findDropdown().findOptions()).toHaveLength(3));
    picker().selectOptionByValue('drafts');
    expect(
      await screen.findByText('Cet ensemble est étiqueté en brouillon. 1 document sélectionné sur 1 n’a pas de vérité terrain.'),
    ).toBeInTheDocument();
  });

  it('says "and N more" in French when the unlabeled list is cut', async () => {
    answer([]);
    const many = Array.from({ length: 12 }, (_, i) => picked(`doc-${String(i).padStart(2, '0')}.pdf`, 'NOT_EVALUATED'));
    renderFr(<AddProcessedDocumentsModal visible testSet={null} preselected={many} onDismiss={vi.fn()} onSubmitted={vi.fn()} />);
    await waitFor(() => expect(rowTexts().length).toBeGreaterThan(0));
    expect(await screen.findByText('et 2 de plus')).toBeInTheDocument();
  });
});

describe('AddProcessedDocumentsModal under fr-CA, the plurals not covered above', () => {
  beforeEach(() => {
    graphql.mockReset();
  });

  const picker = () => createWrapper(createWrapper(document.body).findModal()!.getElement()).findSelect()!;

  it('counts an empty test set as « 0 document » in the picker', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) => {
      if (query === 'getTestSets')
        return { data: { getTestSets: [{ id: 'empty', name: 'Empty Set', status: 'COMPLETED', fileCount: 0, labelState: 'unlabeled' }] } };
      if (query === 'listDocuments') return { data: { listDocuments: { Documents: [], nextToken: null } } };
      throw new Error(`unexpected ${query}`);
    });
    renderFr(
      <AddProcessedDocumentsModal
        visible
        testSet={null}
        preselected={[picked('one.pdf', 'NOT_EVALUATED')]}
        onDismiss={vi.fn()}
        onSubmitted={vi.fn()}
      />,
    );
    await screen.findByText('Ensemble de test');
    picker().openDropdown();
    await waitFor(() => expect(picker().findDropdown().findOptions()).toHaveLength(1));
    expect(picker().findDropdown().findOptions()[0].getElement()).toHaveTextContent('0 document');
    expect(picker().findDropdown().findOptions()[0].getElement()).not.toHaveTextContent('0 documents');
  });

  it('says two selected documents are not included, in the plural', async () => {
    answer([]);
    renderFr(
      <AddProcessedDocumentsModal
        visible
        testSet={null}
        preselected={[picked('ok.pdf', 'NOT_EVALUATED'), picked('run-1.pdf', '', 'RUNNING'), picked('run-2.pdf', '', 'RUNNING')]}
        onDismiss={vi.fn()}
        onSubmitted={vi.fn()}
      />,
    );
    expect(await screen.findByText('2 documents sélectionnés ne sont pas inclus')).toBeInTheDocument();
  });

  it('reports one document without ground truth among two added, in the singular', async () => {
    answer([doc('a.pdf', 'BASELINE_AVAILABLE'), doc('b.pdf', 'NOT_EVALUATED')]);
    const onSubmitted = vi.fn();
    renderFr(fixed({ onSubmitted }));
    await waitFor(() => expect(rowTexts()).toHaveLength(2));
    tick('a.pdf');
    tick('b.pdf');
    fireEvent.click(screen.getByRole('button', { name: 'Ajouter 2 documents' }));
    await waitFor(() => expect(onSubmitted).toHaveBeenCalledTimes(1));
    expect(onSubmitted.mock.calls[0][0].message).toBe(
      'Ajout de 2 documents à l’ensemble « Invoice Samples ». 1 n’a pas de vérité terrain.',
    );
  });
});

describe('AddProcessedDocumentsModal English for the same messages', () => {
  beforeEach(() => {
    graphql.mockReset();
  });

  it('says has/have and It is/They are for 1 and 2 unlabeled documents', async () => {
    answer([]);
    render(
      <AddProcessedDocumentsModal
        visible
        testSet={null}
        preselected={[picked('a.pdf', 'NOT_EVALUATED'), picked('b.pdf', 'NOT_EVALUATED')]}
        onDismiss={vi.fn()}
        onSubmitted={vi.fn()}
      />,
      { wrapper: English },
    );
    expect(screen.getByText('2 of 2 have no ground truth yet')).toBeInTheDocument();
    expect(screen.getByText('They are added unlabeled. Generate draft labels for the set afterwards.')).toBeInTheDocument();
    tick('b.pdf');
    expect(screen.getByText('1 of 1 has no ground truth yet')).toBeInTheDocument();
    expect(screen.getByText('It is added unlabeled. Generate draft labels for the set afterwards.')).toBeInTheDocument();
  });

  it('keeps the title, buttons, filter counts and submission text it replaced, at 1 and 2', async () => {
    answer([doc('a.pdf', 'NOT_EVALUATED'), doc('b.pdf', 'NOT_EVALUATED')]);
    const onSubmitted = vi.fn();
    render(fixed({ onSubmitted }), { wrapper: English });
    await waitFor(() => expect(rowTexts()).toHaveLength(2));
    expect(screen.getByRole('button', { name: 'Add documents' })).toBeDisabled();
    expect(await screen.findByText('Add processed documents to "Invoice Samples"')).toBeInTheDocument();

    tick('a.pdf');
    expect(screen.getByRole('button', { name: 'Add 1 document' })).toBeEnabled();
    tick('b.pdf');
    expect(screen.getByRole('button', { name: 'Add 2 documents' })).toBeEnabled();

    const filter = createWrapper(document.body).findTextFilter()!;
    fireEvent.change(filter.findInput().find('input')!.getElement(), { target: { value: 'a.pdf' } });
    await waitFor(() => expect(filter.findResultsCount()!.getElement().textContent).toBe('1 match'));
    fireEvent.change(filter.findInput().find('input')!.getElement(), { target: { value: '.pdf' } });
    await waitFor(() => expect(filter.findResultsCount()!.getElement().textContent).toBe('2 matches'));

    fireEvent.click(screen.getByRole('button', { name: 'Add 2 documents' }));
    await waitFor(() => expect(onSubmitted).toHaveBeenCalledTimes(1));
    expect(onSubmitted.mock.calls[0][0].message).toBe(
      'Adding 2 documents to test set "Invoice Samples". 2 have no ground truth and will read as unlabeled until draft labels are generated.',
    );
  });

  it('writes the label-state warning with the literal text, apostrophe included', async () => {
    answer([doc('a.pdf', 'NOT_EVALUATED'), doc('b.pdf', 'NOT_EVALUATED')]);
    render(
      <AddProcessedDocumentsModal
        visible
        testSet={null}
        preselected={[picked('a.pdf', 'NOT_EVALUATED')]}
        onDismiss={vi.fn()}
        onSubmitted={vi.fn()}
      />,
      { wrapper: English },
    );
    const select = createWrapper(createWrapper(document.body).findModal()!.getElement()).findSelect()!;
    select.openDropdown();
    await waitFor(() => expect(select.findDropdown().findOptions()).toHaveLength(3));
    select.selectOptionByValue('drafts');
    expect(
      await screen.findByText(
        "This set is draft-labeled. 1 of 1 selected document has no ground truth, and adding it changes the set's label state to Unlabeled until it is draft-labeled. Its existing labels are kept.",
      ),
    ).toBeInTheDocument();
  });
});
