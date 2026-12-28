// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The classification errors table's Issue column sorts by the issue shown, in the UI's
 * language: in French (Canada), with the real catalog, "Aucune section correspondante"
 * (unmatched) comes before "Mauvaise classe" (class), where the stored kinds put class first.
 */

import { act, render } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import ClassificationErrorsPanel from '../ClassificationErrorsPanel';

const FR_CA = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

describe('ClassificationErrorsPanel in French (Canada)', () => {
  it('sorts the Issue column by the issue shown', () => {
    render(
      <IntlProvider locale="fr-CA" defaultLocale="en" messages={FR_CA}>
        <ClassificationErrorsPanel
          classificationErrors={{
            errors: [
              {
                doc_key: 'a-wrong-class.pdf',
                kind: 'class',
                expected_class: 'Invoice',
                predicted_class: 'Receipt',
                expected_pages: [0],
                predicted_pages: [0],
              },
              {
                doc_key: 'z-split.pdf',
                section_id: '1',
                kind: 'unmatched',
                expected_class: 'Invoice',
                predicted_class: null,
                expected_pages: [0, 1],
                predicted_pages: [],
                predicted_sections: [
                  { class: 'Invoice', page_ranges: [[0, 0]] },
                  { class: 'Invoice', page_ranges: [[1, 1]] },
                ],
                predicted_section_count: 2,
              },
            ],
            total: 2,
            documents_affected: 2,
          }}
          testSetId="ts1"
        />
      </IntlProvider>,
    );
    const table = createWrapper().findTable()!;
    act(() => table.findColumnSortingArea(1)!.click());
    const issues = table.findRows().map((_, index) => table.findBodyCell(index + 1, 1)?.getElement().textContent);
    expect(issues).toEqual(['Aucune section correspondante', 'Mauvaise classe']);
  });
});
