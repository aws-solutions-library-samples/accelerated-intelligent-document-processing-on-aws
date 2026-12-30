// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The String Constraints panel of the attribute inspector under `fr-CA` with a marked catalog: its
 * headings, fields, placeholders and the Format drop-down with its options come from the catalog,
 * and in English the regular expression example reads as before, braces included.
 */
import React from 'react';
import { act, screen } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import StringConstraints from '../constraints/StringConstraints';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

// Cloudscape's own French note on the selected option of a drop-down.
const SELECTED_NOTE = 'Sélectionné';

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

describe('StringConstraints', () => {
  it('shows the regular expression example as before in English', () => {
    renderWithIntl(<StringConstraints attribute={{ type: 'string' }} onUpdate={vi.fn()} />);
    expect(screen.getByPlaceholderText('e.g., ^\\d{3}-\\d{2}-\\d{4}$ for SSN format')).toBeTruthy();
    expect(screen.getByText('Format (JSON Schema)')).toBeTruthy();
    expect(screen.getByText('None')).toBeTruthy();
  });

  it('shows only catalog text under fr-CA, with the Format drop-down open', async () => {
    const { container } = renderWithIntl(
      <StringConstraints attribute={{ type: 'string', format: 'uri-template' }} onUpdate={vi.fn()} />,
      FR_CA,
    );
    await screen.findByText(/⟦String Constraints \(JSON Schema\)⟧/);
    expect(textOutsideCatalog(container, { allowed: [] })).toEqual([]);

    const select = createWrapper(container).findSelect()!;
    expect(select.findTrigger().getElement().textContent).toContain('⟦URI Template (e.g., /users/{id})⟧');
    act(() => select.openDropdown());
    const options = select.findDropdown().findOptions();
    expect(options).toHaveLength(20);
    expect(textOutsideCatalog(select.findDropdown().getElement(), { allowed: [SELECTED_NOTE] })).toEqual([]);
  });
});
