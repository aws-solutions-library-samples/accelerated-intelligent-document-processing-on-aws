// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Remove documents dialog under `fr-CA`, rendered from the marked catalog: every text it
 * shows comes from the catalog, apart from the document names. Checked for one document, for
 * more than ten (the "+ N more" line), with reviewed labels in the selection, and for a
 * selection that empties the set.
 */
import React from 'react';
import { screen } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import type { TestSetDocumentItem } from '../TestSetDetail';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

import RemoveDocumentsModal from '../RemoveDocumentsModal';

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const doc = (name: string, labelSource: string | null = null): TestSetDocumentItem => ({
  objectKey: name,
  inputKey: `set/input/${name}`,
  sections: [],
  labelSource,
});

const renderDialog = (documents: TestSetDocumentItem[], remaining: number) =>
  renderWithIntl(
    <RemoveDocumentsModal visible documents={documents} remaining={remaining} submitting={false} onDismiss={vi.fn()} onConfirm={vi.fn()} />,
    FR_CA,
  );

/** The document names, and Cloudscape's French built-ins: the modal close button and the Alert icons. */
const outside = (documents: TestSetDocumentItem[]) =>
  textOutsideCatalog(document.body, {
    allowed: [...documents.map((d) => d.objectKey), 'Fermer le modal', 'Informations', 'Avertissement'],
    attributes: ['aria-label'],
  });

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Remove documents dialog under fr-CA', () => {
  it('takes the dialog for one document that empties the set from the catalog', async () => {
    const documents = [doc('a.pdf', 'reviewed-human')];
    renderDialog(documents, 0);
    await screen.findByText(/⟦Removes ⟧⟦this document⟧⟦ from the test set/);
    expect(screen.getByText(/⟦ of these carries reviewed labels\.⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦This removes every document/)).toBeInTheDocument();
    expect(outside(documents)).toEqual([]);
  });

  it('takes the dialog for more than ten documents from the catalog', async () => {
    const documents = Array.from({ length: 13 }, (_, i) => doc(`doc${i}.pdf`, i < 2 ? 'reviewed-human' : null));
    renderDialog(documents, 5);
    await screen.findByText(/⟦\+ ⟧3⟦ more⟧/);
    expect(screen.getByText(/⟦these ⟧13⟦ documents⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦ of these carry reviewed labels\.⟧/)).toBeInTheDocument();
    expect(outside(documents.slice(0, 10))).toEqual([]);
  });
});
