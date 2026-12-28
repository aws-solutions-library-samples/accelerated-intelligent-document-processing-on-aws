// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * A configuration profile as the screens show it and as the exports write it. On a screen, a
 * missing profile reads N/A from the catalog (marked under fr-CA here); in a download, the same
 * value stays English in every language, so the files read the same for every user.
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import { markedCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { formatConfigVersionLink, formatConfigVersionText, type ConfigVersion } from '../utils/configVersionUtils';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const VERSIONS: ConfigVersion[] = [{ versionName: 'lending' }];

describe('a profile on a screen', () => {
  it('reads N/A from the catalog when there is none', async () => {
    renderWithIntl(<div data-testid="cell">{formatConfigVersionLink(undefined, VERSIONS)}</div>, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: markedCatalog(),
    });
    expect((await screen.findByTestId('cell')).textContent).toBe('⟦N/A⟧');
  });

  it('reads N/A in English', () => {
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <div data-testid="cell">{formatConfigVersionLink(null, VERSIONS)}</div>
      </IntlProvider>,
    );
    expect(screen.getByTestId('cell').textContent).toBe('N/A');
  });
});

describe('a profile in an export', () => {
  const exportText = () => [
    formatConfigVersionText(undefined, VERSIONS),
    formatConfigVersionText('lending', VERSIONS, 7),
    formatConfigVersionText('gone', VERSIONS, 3),
  ];
  const ENGLISH = ['N/A', 'lending r7', 'gone r3 (deleted)'];

  it('stays English when the screen is in fr-CA', async () => {
    renderWithIntl(<div data-testid="export">{exportText().join('|')}</div>, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: markedCatalog(),
    });
    expect((await screen.findByTestId('export')).textContent).toBe(ENGLISH.join('|'));
  });

  it('reads the same when the screen is in English', () => {
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <div data-testid="export">{exportText().join('|')}</div>
      </IntlProvider>,
    );
    expect(screen.getByTestId('export').textContent).toBe(ENGLISH.join('|'));
  });
});
