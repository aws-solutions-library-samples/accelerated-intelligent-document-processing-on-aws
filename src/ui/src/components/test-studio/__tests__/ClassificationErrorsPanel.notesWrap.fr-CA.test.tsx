// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Classification errors panel's notes under a row's predicted classes, in French (Canada): the table does not
 * wrap its cells, and « les 5 premières des 11 sections prédites » is wider than the Predicted class column, so the
 * notes wrap in it rather than being cut (review round 3, S1). The English notes, which fit, read as before.
 */
import { render, screen } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import { describe, expect, it } from 'vitest';

import type { ClassificationErrors } from '../../../graphql/awsjson-types';
import frCA from '../../../i18n/fr-CA.json';
import ClassificationErrorsPanel from '../ClassificationErrorsPanel';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, e]) => [id, e.message]));

const ERRORS: ClassificationErrors = {
  errors: [
    {
      doc_key: 'packet-1.pdf',
      section_id: '1',
      kind: 'unmatched',
      expected_class: 'Invoice',
      expected_pages: [0, 1, 2],
      predicted_pages: [0, 1, 2],
      predicted_sections: Array.from({ length: 5 }, (_, i) => ({ class: i % 2 ? 'Receipt' : 'Invoice', pages: [i] })),
      predicted_section_count: 11,
      predicted_sections_incomplete: true,
    },
  ],
  total: 1,
  documents_affected: 1,
};

/** The element that holds a note's text, and whether it wraps. */
const wraps = (text: RegExp): boolean => {
  const note = screen.getByText(text);
  return getComputedStyle(note).whiteSpace === 'normal' || note.closest<HTMLElement>('[style*="white-space: normal"]') !== null;
};

describe('the Classification errors notes in French (Canada)', () => {
  it('wrap in the Predicted class column instead of being cut', () => {
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR}>
        <MemoryRouter>
          <ClassificationErrorsPanel classificationErrors={ERRORS} testSetId="ts1" />
        </MemoryRouter>
      </IntlProvider>,
    );
    expect(wraps(/les 5 premières des 11 sections prédites/)).toBe(true);
    expect(wraps(/certaines pages non enregistrées/)).toBe(true);
  });
});
