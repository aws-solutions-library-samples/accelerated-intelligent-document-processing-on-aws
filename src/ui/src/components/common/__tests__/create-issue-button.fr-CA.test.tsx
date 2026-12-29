// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/** The "Create GitHub issue" menu passes the French notes to both builders. */

import React from 'react';
import { fireEvent, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { feedbackNotes, REDACTION_NOTE } from '../../../utils/github-feedback';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
vi.mock('../../../hooks/use-deployment-context', () => ({ default: () => ({}) }));

import CreateIssueButton from '../create-issue-button';
import { createIntl } from 'react-intl';

const FR_REDACTION = '> ⚠ Les tickets de ce dépôt sont publics. **Masquez toute donnée sensible de document** avant l’envoi.';

describe('CreateIssueButton notes', () => {
  it('under fr-CA, both links carry the English note, then the French one', async () => {
    renderWithIntl(<CreateIssueButton findings="réponse" />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: { 'feedback.issueNote.redaction': FR_REDACTION, 'common.createIssueButton.label': 'Créer un ticket GitHub' },
    });
    fireEvent.click(await screen.findByRole('button', { name: 'Créer un ticket GitHub' }));
    const links = screen
      .getAllByRole('menuitem')
      .map((item) => item.querySelector('a')?.getAttribute('href') ?? item.getAttribute('href') ?? '');
    expect(links).toHaveLength(2);
    for (const href of links) {
      expect(new URL(href).searchParams.get('additional-context')).toBe(`${REDACTION_NOTE}\n${FR_REDACTION}\n\nréponse`);
    }
  });

  it('under en, the notes equal the English constants, so nothing is added', () => {
    const intl = createIntl({ locale: 'en' });
    expect(feedbackNotes(intl)).toEqual({
      redaction: REDACTION_NOTE,
      truncation: '…(truncated — use "Copy full details" in the app and paste the rest here)',
    });
  });
});
