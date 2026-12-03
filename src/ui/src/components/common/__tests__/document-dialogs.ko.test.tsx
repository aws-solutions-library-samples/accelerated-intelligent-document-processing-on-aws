// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Delete, Abort and Reprocess dialogs under `ko`: with a fixture catalog their titles read
 * Korean, each count through the plural shape a Korean catalog holds: an exact `=0` branch where
 * the English has one, and otherwise the single `other` branch, which Korean's one plural
 * category makes render for 1 as for 3 (`워크플로 1개 중단`, `워크플로 3개 중단`), with the counter
 * word after the noun. The dialog titles are noun phrases with no period.
 */
import React from 'react';
import { waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

// One value per mocked hook for every render: the Reprocess dialog's effects depend on them.
const state = vi.hoisted(() => {
  const options = [{ label: 'default (Active)', value: 'default' }];
  return {
    versions: { versions: [{ versionName: 'default', isActive: true }], getVersionOptions: () => options },
    config: { mergedConfig: {}, loading: false, error: null },
    revisions: { revisions: [], profileMatchesPublished: null, loading: false, error: null, loadRevisions: () => undefined },
  };
});

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => state.versions }));
vi.mock('../../../hooks/use-configuration', () => ({ default: () => state.config }));
vi.mock('../../../hooks/use-config-profile-revisions', () => ({ default: () => state.revisions }));

import DeleteDocumentModal from '../DeleteDocumentModal';
import AbortWorkflowModal from '../AbortWorkflowModal';
import ReprocessDocumentModal from '../ReprocessDocumentModal';

/** The strings the assertions read, as `ko.json` holds them; the rest fall back to English. */
const KO = {
  'documents.deleteModal.title': '{count, plural, =0 {문서 삭제} other {문서 삭제}}',
  'documents.abortModal.title': '{count, plural, =0 {워크플로를 중단할 수 없음} other {워크플로 #개 중단}}',
  'documents.reprocessModal.title': '{count, plural, =0 {문서 재처리} other {문서 #개 재처리}}',
};
const KO_LOCALE = { locale: 'ko', enabledLocales: ['en', 'ko'], messages: KO } as const;

const documents = (count: number) => Array.from({ length: count }, (_, i) => ({ objectKey: `in/doc-${i + 1}.pdf` }));
const withStatuses = (statuses: string[]) => statuses.map((objectStatus, i) => ({ objectKey: `in/doc-${i + 1}.pdf`, objectStatus }));

const deleteDialog = (count: number) => (
  <DeleteDocumentModal visible onDismiss={vi.fn()} onConfirm={vi.fn()} selectedItems={documents(count)} />
);
const abortDialog = (statuses: string[]) => (
  <AbortWorkflowModal visible onDismiss={vi.fn()} onConfirm={vi.fn()} selectedItems={withStatuses(statuses)} />
);
const reprocessDialog = (count: number) => (
  <ReprocessDocumentModal visible onDismiss={vi.fn()} onConfirm={vi.fn()} selectedItems={documents(count)} />
);

// The selections behind the Abort dialog's title forms: no document it can abort, one, three.
const NONE_ABORTABLE = ['COMPLETED'];
const ONE_ABORTABLE = ['RUNNING'];
const THREE_ABORTABLE = ['RUNNING', 'QUEUED', 'OCR'];

/** The open dialog's title. */
const title = (): string | null => createWrapper().findModal()!.findHeader()!.getElement().textContent;

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

describe('the document dialogs under ko', () => {
  it('titles the Delete dialog the same for one and for three documents, as Korean marks no plural', async () => {
    const { rerender } = renderWithIntl(deleteDialog(1), KO_LOCALE);
    // Awaited: the catalog arrives asynchronously, as the chunk does in the browser.
    await waitFor(() => expect(title()).toBe('문서 삭제'));
    rerender(deleteDialog(3));
    expect(title()).toBe('문서 삭제');
  });

  it('titles the Abort dialog through the =0 branch, then the other branch for one and for three', async () => {
    const { rerender } = renderWithIntl(abortDialog(NONE_ABORTABLE), KO_LOCALE);
    await waitFor(() => expect(title()).toBe('워크플로를 중단할 수 없음'));
    // One document: Korean has no `one` category, so the `other` branch renders with # = 1.
    rerender(abortDialog(ONE_ABORTABLE));
    expect(title()).toBe('워크플로 1개 중단');
    rerender(abortDialog(THREE_ABORTABLE));
    expect(title()).toBe('워크플로 3개 중단');
    expect(title()).not.toMatch(/[.。]$/);
  });

  it('titles the Reprocess dialog with the counter word after the noun', async () => {
    renderWithIntl(reprocessDialog(3), KO_LOCALE);
    await waitFor(() => expect(title()).toBe('문서 3개 재처리'));
  });
});
