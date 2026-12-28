// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The alert the results page shows when its Config export does not open: the
 * run's configuration could not be loaded, or the run has none (#2701 made the
 * page fetch it on demand). Before it, either case only stopped the button's
 * spinner, with the reason in the browser console. The French is read from the
 * committed `fr-CA.json`, so the assertions read the translations that ship.
 */

import { fireEvent, screen } from '@testing-library/react';
import React from 'react';
import { describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

import RunConfigExportAlert from '../RunConfigExportAlert';

const FR = Object.fromEntries(Object.entries(frCA as Record<string, { message: string }>).map(([id, entry]) => [id, entry.message]));

describe('RunConfigExportAlert', () => {
  it('renders nothing when the export opened', () => {
    const { container } = renderWithIntl(<RunConfigExportAlert problem={null} onDismiss={() => {}} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('says the configuration could not be loaded when the fetch failed', () => {
    renderWithIntl(<RunConfigExportAlert problem="fetchFailed" onDismiss={() => {}} />);
    expect(screen.getByText('The configuration could not be loaded')).toBeInTheDocument();
    expect(screen.getByText(/could not be loaded, so it cannot be exported/)).toBeInTheDocument();
    expect(screen.queryByText('No configuration to export')).not.toBeInTheDocument();
  });

  it('says the run has no configuration when it has none', () => {
    renderWithIntl(<RunConfigExportAlert problem="noConfig" onDismiss={() => {}} />);
    expect(screen.getByText('No configuration to export')).toBeInTheDocument();
    expect(screen.getByText('This test run has no captured configuration, so there is nothing to export.')).toBeInTheDocument();
    expect(screen.queryByText('The configuration could not be loaded')).not.toBeInTheDocument();
  });

  it('says the configuration could not be exported when writing the file failed', () => {
    const { container } = renderWithIntl(<RunConfigExportAlert problem="exportFailed" onDismiss={() => {}} />);
    expect(screen.getByText('The configuration could not be exported')).toBeInTheDocument();
    expect(screen.getByText(/so nothing was downloaded/)).toBeInTheDocument();
    expect(screen.queryByText('The configuration could not be loaded')).not.toBeInTheDocument();
    expect(container.querySelector('[class*="type-error"]')).not.toBeNull();
  });

  it('is an error when the fetch failed and a warning when there is no configuration', () => {
    const failed = renderWithIntl(<RunConfigExportAlert problem="fetchFailed" onDismiss={() => {}} />);
    expect(failed.container.querySelector('[class*="type-error"]')).not.toBeNull();
    expect(failed.container.querySelector('[class*="type-warning"]')).toBeNull();
    failed.unmount();
    const none = renderWithIntl(<RunConfigExportAlert problem="noConfig" onDismiss={() => {}} />);
    expect(none.container.querySelector('[class*="type-warning"]')).not.toBeNull();
    expect(none.container.querySelector('[class*="type-error"]')).toBeNull();
  });

  it('can be dismissed', () => {
    const onDismiss = vi.fn();
    renderWithIntl(<RunConfigExportAlert problem="fetchFailed" onDismiss={onDismiss} />);
    fireEvent.click(screen.getByRole('button'));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['fetchFailed', 'testStudio.results.configExport.fetchFailed'],
    ['noConfig', 'testStudio.results.configExport.noConfig'],
    ['exportFailed', 'testStudio.results.configExport.exportFailed'],
  ] as const)('reads French under fr-CA (%s)', async (problem, id) => {
    expect(FR[`${id}.header`]).toBeTruthy();
    renderWithIntl(<RunConfigExportAlert problem={problem} onDismiss={() => {}} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: FR,
    });
    expect(await screen.findByText(FR[`${id}.header`])).toBeInTheDocument();
    expect(screen.getByText(FR[`${id}.body`])).toBeInTheDocument();
  });
});
