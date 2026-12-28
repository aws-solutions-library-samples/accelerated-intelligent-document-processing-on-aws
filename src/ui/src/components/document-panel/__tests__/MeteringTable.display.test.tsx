// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Estimated Cost table's display under fr-CA and en: the Value column is grouped the way the
 * language groups numbers, a subtotal row shows its whole label even when it is long, and the
 * prompt-cache note wraps between words only.
 */

import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { formatNumber } from '../../../i18n/format';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));
const PRICING = vi.hoisted(() => ({
  pricing: { pricing: [{ name: 'bedrock/m', units: [{ name: 'inputTokens', price: '2.0E-6' }] }] },
  nonChargeableUnits: {},
  loading: false,
}));
vi.mock('../../../hooks/use-pricing', () => ({ default: () => PRICING }));

import MeteringTable from '../MeteringTable';

const METERING = {
  'AutoDetectSections/bedrock/m': { inputTokens: 29260, cacheReadInputTokens: 100, requests: 1 },
  'OCR/bedrock/m': { inputTokens: 21.9 },
};

const FR = {
  'documents.estimatedCost.phase.autoDetectSections': 'Détection automatique des sections',
  'documents.estimatedCost.subtotal': 'Sous-total {context}',
  'common.pricingUnit.inputTokens': 'jetons d’entrée',
  'common.pricingUnit.cacheReadInputTokens': 'jetons lus du cache',
  'documents.estimatedCost.costCell': '{label} : {cost}',
};

const bodyRows = () =>
  within(screen.getByRole('table'))
    .getAllByRole('row')
    .map((row) =>
      within(row)
        .queryAllByRole('cell')
        .map((c) => c.textContent ?? ''),
    )
    .filter((cells) => cells.length > 0);

describe('the Estimated Cost display', () => {
  it('groups the Value column the French way under fr-CA and shows the whole subtotal label', async () => {
    renderWithIntl(<MeteringTable meteringData={METERING} />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });
    await waitFor(() => expect(bodyRows().map((r) => r[0])).toContain('Détection automatique des sections'));
    const values = bodyRows().map((r) => r[3]);
    expect(values).toContain(formatNumber(29260, 'fr-CA'));
    expect(formatNumber(29260, 'fr-CA')).not.toBe('29260');
    expect(values).toContain(formatNumber(21.9, 'fr-CA'));
    expect(bodyRows().map((r) => r[5])).toContainEqual(expect.stringMatching(/^Sous-total Détection automatique des sections : /));
  });

  it('wraps the subtotal label and the prompt-cache note between words only', async () => {
    renderWithIntl(<MeteringTable meteringData={METERING} />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });
    await waitFor(() => expect(screen.getByRole('table')).toBeInTheDocument());
    const label =
      (await screen.findByText(/^Sous-total Détection automatique/)).closest('div[style]') ?? screen.getByText(/^Sous-total Détection/);
    expect(label).toHaveStyle({ whiteSpace: 'normal', wordBreak: 'normal', overflowWrap: 'normal' });
    const headline = screen.getByText(/^Prompt cache: /);
    expect(headline).toHaveStyle({ wordBreak: 'normal', overflowWrap: 'normal' });
  });

  it('groups the Value column with a comma under en', async () => {
    renderWithIntl(<MeteringTable meteringData={METERING} />);
    await waitFor(() => expect(bodyRows().map((r) => r[3])).toContain('29,260'));
    expect(bodyRows().map((r) => r[3])).toContain('21.9');
  });

  it('labels the Unit column under fr-CA, leaves an unlabelled unit as stored, and reads the stored units under en', async () => {
    renderWithIntl(<MeteringTable meteringData={METERING} />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });
    await waitFor(() => expect(bodyRows().map((r) => r[2])).toContain('jetons d’entrée'));
    expect(bodyRows().map((r) => r[2])).toContain('jetons lus du cache');
    expect(bodyRows().map((r) => r[2])).toContain('requests');
  });

  it('reads the units as stored under en', async () => {
    renderWithIntl(<MeteringTable meteringData={METERING} />);
    await waitFor(() => expect(bodyRows().map((r) => r[2])).toContain('inputTokens'));
    expect(bodyRows().map((r) => r[2])).toEqual(expect.arrayContaining(['cacheReadInputTokens', 'requests']));
  });
});
