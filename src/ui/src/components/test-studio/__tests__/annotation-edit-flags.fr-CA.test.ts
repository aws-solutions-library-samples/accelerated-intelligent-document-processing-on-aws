// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The copy `annotation-edit-flags.ts` words with the caller's `intl`, under `fr-CA` from the
 * marked catalog, and again in English after a language switch. The English shims the edit
 * screen still reads keep the English they had.
 */
import { cleanup, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { useIntl } from 'react-intl';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog } from '../../../test-utils/markedCatalog';
import { renderHookWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

import {
  DRAFT_PROMPT_BODY,
  DRAFT_PROMPT_HEADER,
  draftBadgeHover,
  draftBadgeHoverText,
  groundTruthAlertSuffix,
  groundTruthAlertSuffixText,
  queueEmptyText,
  versionBadgeLabel,
  versionBadgeText,
} from '../annotation-edit-flags';

const DRAFT = { baseVersion: 1, draftVersion: 1200 };
const fr = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const useCopy = () => {
  const intl = useIntl();
  return {
    badge: versionBadgeLabel(intl, DRAFT),
    hover: draftBadgeHoverText(intl, DRAFT),
    canSave: groundTruthAlertSuffixText(intl, true),
    readOnly: groundTruthAlertSuffixText(intl, false),
    filtered: queueEmptyText(intl, 'inv'),
    empty: queueEmptyText(intl, ''),
  };
};

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the annotation copy under fr-CA', () => {
  it('comes from the catalog, and follows a switch back to English', async () => {
    const view = renderHookWithIntl(useCopy, fr);
    // The catalog arrives asynchronously, as its chunk does in the browser.
    await waitFor(() => expect(view.result.current.empty).toBe('⟦No documents to review.⟧'));
    expect(view.result.current).toEqual({
      // A version number is never grouped: v1200, not v1 200.
      badge: '⟦v⟧1⟦ → v⟧1200',
      hover: '⟦Corrections go into version v⟧1200⟦; v⟧1⟦ is preserved.⟧',
      canSave: ' ⟦Save keeps your changes; ⟧⟦Process Changes⟧⟦ writes the ground truth and counts the document as reviewed.⟧',
      readOnly: ' ⟦Only its assignee, an Admin or an Author can change it — you can inspect the values below.⟧',
      filtered: '⟦No document matches "⟧inv⟦".⟧',
      empty: '⟦No documents to review.⟧',
    });

    view.setLocale('en');
    expect(view.result.current).toEqual({
      badge: 'v1 → v1200',
      hover: 'Corrections go into version v1200; v1 is preserved.',
      canSave: ' Save keeps your changes; Process Changes writes the ground truth and counts the document as reviewed.',
      readOnly: ' Only its assignee, an Admin or an Author can change it — you can inspect the values below.',
      filtered: 'No document matches "inv".',
      empty: 'No documents to review.',
    });
  });

  it('keeps the English shims the edit screen reads unchanged', () => {
    expect(versionBadgeText(DRAFT)).toBe('v1 → v1200');
    expect(draftBadgeHover(DRAFT)).toBe('Corrections go into version v1200; v1 is preserved.');
    expect(groundTruthAlertSuffix(false)).toBe(
      ' Only its assignee, an Admin or an Author can change it — you can inspect the values below.',
    );
    expect(DRAFT_PROMPT_HEADER).toBe('Save keeps a draft');
    expect(DRAFT_PROMPT_BODY).toMatch(/^Process Changes opens the next version/);
  });
});
