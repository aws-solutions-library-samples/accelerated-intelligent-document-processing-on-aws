// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Estimated Cost table's phases. English shows each phase as metered, in the Context column
 * and before Subtotal. Under fr-CA a known phase reads from the catalog in both places, and a phase
 * the map does not know stays as metered. The rows keep the pipeline order of the codes, not the
 * order of the labels.
 */

import { render, screen, waitFor, within } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
const PRICING = vi.hoisted(() => ({
  pricing: { pricing: [{ name: 'bedrock/m', units: [{ name: 'outputTokens', price: '2.0E-6' }] }] },
  nonChargeableUnits: {},
  loading: false,
}));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => PRICING }));

import MeteringTable from '../MeteringTable';

// Written out of pipeline order on purpose; a phase the map does not know sorts after the known ones.
const METERING = {
  'Summarization/bedrock/m': { outputTokens: 10 },
  'Zeta/bedrock/m': { outputTokens: 10 },
  'OCR/bedrock/m': { outputTokens: 10 },
  'Assessment/bedrock/m': { outputTokens: 10 },
};

const FR = {
  'documents.estimatedCost.phase.ocr': 'Reconnaissance de texte',
  'documents.estimatedCost.phase.summarization': 'Synthèse',
  'documents.estimatedCost.phase.assessment': 'Évaluation de la confiance',
  'documents.estimatedCost.subtotal': 'Sous-total : {context}',
};

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

/** The first column of the phase rows, and the text of the subtotal rows, in table order. */
const rows = () => {
  const body = within(screen.getByRole('table')).getAllByRole('row').slice(1);
  return body.map((row) =>
    within(row)
      .getAllByRole('cell')
      .map((c) => c.textContent ?? ''),
  );
};
const phaseColumn = () =>
  rows()
    .map((cells) => cells[0])
    .filter(Boolean);

describe('the Estimated Cost phases', () => {
  it('reads each phase as metered under en, in pipeline order', () => {
    render(<MeteringTable meteringData={METERING} />, { wrapper: English });
    expect(phaseColumn()).toEqual(['OCR', 'Summarization', 'Assessment', 'Zeta']);
    const text = screen.getByRole('table').textContent ?? '';
    for (const phase of ['OCR', 'Summarization', 'Assessment', 'Zeta']) expect(text).toContain(`${phase} Subtotal`);
  });

  it('reads known phases from the catalog under fr-CA, keeps the code order, and leaves an unknown phase as metered', async () => {
    renderWithIntl(<MeteringTable meteringData={METERING} />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });
    await waitFor(() => expect(phaseColumn()).toEqual(['Reconnaissance de texte', 'Synthèse', 'Évaluation de la confiance', 'Zeta']));
    const text = screen.getByRole('table').textContent ?? '';
    expect(text).toContain('Sous-total : Reconnaissance de texte');
    expect(text).toContain('Sous-total : Synthèse');
    expect(text).toContain('Sous-total : Zeta');
    expect(text).not.toContain('OCR Subtotal');
  });

  it('labels eight more phases the backend meters, as metered under en and from the catalog under fr-CA', async () => {
    const phases = [
      'Evaluation',
      'ExtractionEscalation',
      'SectionVectors',
      'Workflows',
      'Routing',
      'ApplyReviewChanges',
      'PolicyClassification',
      'Z3ValueExtraction',
    ];
    const metering = Object.fromEntries(phases.map((p) => [`${p}/bedrock/m`, { outputTokens: 10 }]));
    const fr = Object.fromEntries(
      phases.map((p) => [`documents.estimatedCost.phase.${p.charAt(0).toLowerCase()}${p.slice(1)}`, `FR ${p}`]),
    );
    const { unmount } = render(<MeteringTable meteringData={metering} />, { wrapper: English });
    expect(phaseColumn()).toEqual([...phases].sort());
    unmount();
    renderWithIntl(<MeteringTable meteringData={metering} />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: fr });
    await waitFor(() => expect(phaseColumn()).toEqual([...phases].sort().map((p) => `FR ${p}`)));
  });
});
