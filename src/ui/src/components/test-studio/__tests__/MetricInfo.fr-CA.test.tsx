// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * A metric's information icon and the names the results and comparison tables give a backend
 * metric key. The icon's accessible label names the metric from the catalog (it named it by its
 * English key before), and follows a switch of language; a row's name is the key's message, or
 * the key spelled out, as before, for a key this build does not know.
 */

import React from 'react';
import { screen } from '@testing-library/react';
import { createIntl } from 'react-intl';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import MetricInfo, { metricRowName } from '../utils/MetricInfo';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
});

const en = createIntl({ locale: 'en', defaultLocale: 'en' });

describe('the information icon', () => {
  it('names its metric from the catalog, and again after a switch to English', async () => {
    const view = renderWithIntl(<MetricInfo metric="falseAlarmRate" />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: markedCatalog(),
    });
    expect(await screen.findByRole('button', { name: '⟦Information about the ⟧⟦False Alarm Rate⟧⟦ metric⟧' })).toBeTruthy();

    view.setLocale('en');
    expect(await screen.findByRole('button', { name: 'Information about the False Alarm Rate metric' })).toBeTruthy();
  });

  it('keeps the English label it had for every metric but the two named by their codes', () => {
    renderWithIntl(
      <>
        <MetricInfo metric="avgWeightedScore" />
        <MetricInfo metric="ecarb30" />
        <MetricInfo metric="aurocIncludingEmpty" />
      </>,
    );
    expect(screen.getByRole('button', { name: 'Information about the Avg Weighted Score metric' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Information about the ECARB@30 metric' })).toBeTruthy();
    // It read "AUROC_INCLUDING_EMPTY"; it now names the row it explains.
    expect(screen.getByRole('button', { name: 'Information about the AUROC incl. Empty Values metric' })).toBeTruthy();
  });
});

describe('metricRowName', () => {
  it('spells a known key as the tables always did, in English', () => {
    expect(metricRowName('f1_score', en)).toBe('F1 Score');
    expect(metricRowName('false_discovery_rate', en)).toBe('False Discovery Rate');
    expect(metricRowName('correctly_split_without_order', en)).toBe('Correctly Split Without Order');
    expect(metricRowName('v_measure', en)).toBe('V Measure');
  });

  it('takes a known key from the catalog under fr-CA', () => {
    const frMarked = createIntl({ locale: 'fr-CA', defaultLocale: 'en', messages: markedCatalog() as never });
    expect(metricRowName('total_pages', frMarked)).toBe('⟦Total Pages⟧');
    expect(metricRowName('rand_index', frMarked)).toBe('⟦Rand Index⟧');
  });

  it('spells out a key it does not know, and never reads an inherited property', () => {
    expect(metricRowName('boundary_accuracy', en)).toBe('Boundary Accuracy');
    expect(metricRowName('constructor', en)).toBe('Constructor');
  });
});
