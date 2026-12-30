// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Test Studio info panel under `fr-CA`, rendered from the marked catalog: every text it shows
 * comes from the catalog, and its links keep the documentation pages they open.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import ToolsPanel from '../tools-panel';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const DOCS = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

describe('the Test Studio info panel', () => {
  it('takes every text from the catalog under fr-CA', async () => {
    const { container } = renderWithIntl(<ToolsPanel />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() });
    expect(await screen.findByText('⟦Features⟧')).toBeTruthy();
    expect(container.textContent).toContain('⟦Test Sets:⟧⟦ Create and manage collections');
    expect(textOutsideCatalog(container, { attributes: ['aria-label'] })).toEqual([]);
  });

  it('keeps its English and its links', () => {
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <ToolsPanel />
      </IntlProvider>,
    );
    expect(screen.getByText('Test Sets:').tagName).toBe('STRONG');
    expect(
      screen.getByText('Compare results across multiple test runs to measure the impact of configuration changes', { exact: false }),
    ).toBeTruthy();
    expect(screen.getByRole('link', { name: 'Evaluation' }).getAttribute('href')).toBe(`${DOCS}/evaluation/`);
    expect(screen.getByRole('link', { name: 'Enhanced Reporting' }).getAttribute('href')).toBe(`${DOCS}/evaluation-enhanced-reporting/`);
  });
});
