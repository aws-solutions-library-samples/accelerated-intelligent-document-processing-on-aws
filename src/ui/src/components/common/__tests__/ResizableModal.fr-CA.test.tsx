// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The resize handle of a dialog under `fr-CA`: with a fixture catalog its screen-reader name and
 * its tooltip read French; under `en` they read today's English.
 */
import React from 'react';
import { screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { I18n } from 'aws-amplify/utils';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

import ResizableModal from '../ResizableModal';

const FR = {
  'common.resizableModal.handleLabel':
    'Redimensionner la boîte de dialogue. Les touches fléchées changent la largeur; Début l’ajuste à la fenêtre.',
  'common.resizableModal.handleTitle': 'Faites glisser pour redimensionner. Double-cliquez pour ajuster à la fenêtre.',
};

const modal = (
  <ResizableModal visible header="Compare" onDismiss={() => undefined}>
    <div>diff</div>
  </ResizableModal>
);

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the resize handle', () => {
  it('reads French under fr-CA', async () => {
    renderWithIntl(modal, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: FR });
    const handle = await screen.findByRole('separator', { name: FR['common.resizableModal.handleLabel'] });
    expect(handle).toHaveAttribute('title', FR['common.resizableModal.handleTitle']);
  });

  it('reads today’s English under en', () => {
    renderWithIntl(modal);
    const handle = screen.getByRole('separator', { name: 'Resize dialog. Arrow keys change the width; Home fits the window.' });
    expect(handle).toHaveAttribute('title', 'Drag to resize. Double-click to fit the window.');
  });
});
