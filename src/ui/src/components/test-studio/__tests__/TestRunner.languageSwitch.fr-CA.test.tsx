// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Run Test Set form keeps the chosen test set and profile as values: after a language
 * switch both fields read their option labels (catalog text) in the new language. A Context
 * the user typed stays as typed; the default Context is written again in the new language.
 */

import React from 'react';
import { act, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { I18n } from 'aws-amplify/utils';
import { useIntl } from 'react-intl';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  startTestRun: 'startTestRun',
  getTestSets: 'getTestSets',
  getTestSetVersions: 'getTestSetVersions',
}));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: function useConfigurationVersions() {
    const intl = useIntl();
    const versions = [{ versionName: 'lending', isActive: true }];
    return {
      versions,
      loading: false,
      // A new array on every call, as the real hook's; the active profile's label is catalog text.
      getVersionOptions: () => [
        {
          label: intl.formatMessage({ id: 'common.configProfileOptions.active', defaultMessage: '{name} (Active)' }, { name: 'lending' }),
          value: 'lending',
        },
      ],
    };
  },
}));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ isAdmin: true }) }));
vi.mock('../../common/ConfigRevisionSelector', () => ({ default: () => null }));

import TestRunner from '../TestRunner';

const SET = { id: 'set-1', name: 'invoices', filePattern: '*.pdf', fileCount: 4, status: 'COMPLETED' };

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Run Test Set form across a language switch', () => {
  it('relabels the chosen test set and profile in the new language', async () => {
    graphql.mockImplementation(({ query }: { query: string }) =>
      Promise.resolve(query === 'getTestSets' ? { data: { getTestSets: [SET] } } : { data: { getTestSetVersions: [] } }),
    );
    const view = renderWithIntl(<TestRunner onTestStart={vi.fn()} onTestComplete={vi.fn()} activeTestRuns={[]} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: markedCatalog(),
    });
    await waitFor(() => expect(graphql).toHaveBeenCalledWith({ query: 'getTestSets' }));
    const wrapper = createWrapper(view.container);
    const field = (index: number) => wrapper.findAllSelects()[index].findTrigger().getElement().textContent;

    const [setSelect] = wrapper.findAllSelects();
    act(() => setSelect.openDropdown());
    act(() => setSelect.selectOptionByValue('set-1'));
    await waitFor(() => expect(field(0)).toContain('invoices'));
    expect(field(0)).toContain('⟦');
    expect(field(2)).toContain('⟦');

    view.setLocale('en');
    await waitFor(() => expect(field(0)).toBe('invoices (*.pdf) - 4 files'));
    expect(field(2)).toBe('lending (Active)');
  });
});

describe("the Run Test Set form's Context across a language switch", () => {
  /** The form in French with a test set chosen, once its Context holds the default the form writes. */
  const renderWithSetChosen = async () => {
    graphql.mockImplementation(({ query }: { query: string }) =>
      Promise.resolve(query === 'getTestSets' ? { data: { getTestSets: [SET] } } : { data: { getTestSetVersions: [] } }),
    );
    const view = renderWithIntl(<TestRunner onTestStart={vi.fn()} onTestComplete={vi.fn()} activeTestRuns={[]} />, {
      locale: 'fr-CA',
      enabledLocales: ['en', 'fr-CA'],
      messages: markedCatalog(),
    });
    await waitFor(() => expect(graphql).toHaveBeenCalledWith({ query: 'getTestSets' }));
    const wrapper = createWrapper(view.container);
    const [setSelect] = wrapper.findAllSelects();
    act(() => setSelect.openDropdown());
    act(() => setSelect.selectOptionByValue('set-1'));
    const context = () => wrapper.findTextarea()!.getTextareaValue();
    await waitFor(() => expect(context()).toContain('⟦'));
    const setField = () => wrapper.findAllSelects()[0].findTrigger().getElement().textContent;
    return { view, wrapper, context, setField };
  };

  it('keeps a Context the user typed', async () => {
    const { view, wrapper, context, setField } = await renderWithSetChosen();
    act(() => wrapper.findTextarea()!.setTextareaValue('Lot de mars, relu à la main'));

    view.setLocale('en');
    await waitFor(() => expect(setField()).toBe('invoices (*.pdf) - 4 files'));
    expect(context()).toBe('Lot de mars, relu à la main');
  });

  it('writes the default Context the user left as it is in the new language', async () => {
    const { view, context } = await renderWithSetChosen();

    view.setLocale('en');
    await waitFor(() => expect(context()).toBe('Test set: invoices (*.pdf) using version (lending) with 4 files'));
  });
});
