// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The Generate synthetic documents dialog and its form under `fr-CA`, rendered from the
 * marked catalog: every text comes from the catalog, apart from fixture data (profiles,
 * classes, test sets, suggestions, a generator's own reason), the amounts and numbers
 * `Intl` formats and Cloudscape's own French built-ins.
 *
 * The form needs the `idp-data-generator` (Test Set Generator) extension, which the review
 * stack does not have, so these tests are the only check of it on screen. They open each
 * mode (description, configuration), each destination (new, existing), the estimate and
 * its absence, the suggestions, every field error, the drop-downs' empty and loading
 * states, the test-set load warning and the submit failure (which follows a switch back
 * to English), and the review summary the create wizard shows.
 */

import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { KeyValuePairs } from '@cloudscape-design/components';
import { act, cleanup, fireEvent, screen, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { formatUsDollars } from '../../../i18n/format';
import type { CostEstimate } from '../../../hooks/use-synthetic-data-generator';
import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const ESTIMATE: CostEstimate = {
  documents: 5,
  estimated_usd_low: 2,
  estimated_usd_high: 4,
  estimated_minutes_low: 3,
  estimated_minutes_high: 6,
};

const generator = vi.hoisted(() => ({
  estimate: null as unknown,
  suggestions: [] as string[],
  generateFromPrompt: vi.fn(),
  generateFromConfig: vi.fn(),
}));
vi.mock('../../../hooks/use-synthetic-data-generator', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../hooks/use-synthetic-data-generator')>();
  const getEstimate = async () => generator.estimate;
  const suggestScenario = async () => generator.suggestions;
  return {
    ...actual,
    default: () => ({
      available: true,
      submitting: false,
      generateFromPrompt: (...a: unknown[]) => generator.generateFromPrompt(...a),
      generateFromConfig: (...a: unknown[]) => generator.generateFromConfig(...a),
      suggestScenario,
      getEstimate,
    }),
  };
});

const versions = vi.hoisted(() => ({
  fetchVersion: vi.fn(),
}));
vi.mock('../../../hooks/use-configuration-versions', () => ({
  default: () => ({ versions: [{ versionName: 'lending' }, { versionName: 'empty-profile' }], fetchVersion: versions.fetchVersion }),
}));

const testSets = vi.hoisted(() => ({ reply: (): Promise<unknown> => Promise.resolve({ data: { getTestSets: [] } }) }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: () => testSets.reply() }) }));
vi.mock('../../../graphql/generated', () => ({ getTestSets: 'getTestSets' }));

// Imported after the mocks, which vitest hoists.
import GenerateSyntheticDataModal from '../GenerateSyntheticDataModal';
import { useGenerateSyntheticForm } from '../useGenerateSyntheticForm';
import { UiError } from '../../../hooks/utils/graphql-error';

const SETS = [
  { id: 'invoices', name: 'Invoices', status: 'COMPLETED' },
  { id: 'w2', name: 'W2 Synthetic', status: 'COMPLETED' },
];
const SUGGESTIONS = ['Retail owners', 'Travel-heavy expense reports'];

/** Fixture data, `Intl` output and Cloudscape's own French built-ins the dialog shows unmarked. */
const ALLOWED = [
  'lending',
  'empty-profile',
  'Payslip',
  'Payslips',
  'Invoice',
  'Invoices',
  'W2 Synthetic',
  ...SUGGESTIONS,
  'Quota exceeded',
  'Bad name!',
  // The amounts, as formatUsDollars formats them for fr-CA.
  formatUsDollars(2, 'fr-CA', { fractionDigits: 0 }),
  formatUsDollars(4, 'fr-CA', { fractionDigits: 0 }),
  // Cloudscape's own French built-ins: the Alert status icons, the Modal close button, the
  // "selected" label of a chosen option.
  'Informations',
  'Avertissement',
  'Erreur',
  'Fermer le modal',
  'Sélectionné',
];

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const dialog = (): HTMLElement => document.querySelector('[role="dialog"]') as HTMLElement;
const outside = (root: Element = dialog()): string[] => textOutsideCatalog(root, { allowed: ALLOWED, attributes: ['aria-label'] });

const renderModal = (props: Partial<React.ComponentProps<typeof GenerateSyntheticDataModal>> = {}) =>
  renderWithIntl(<GenerateSyntheticDataModal visible onDismiss={vi.fn()} onStarted={vi.fn()} {...props} />, FR_CA);

const countInput = (): HTMLInputElement => dialog().querySelector('input[type="number"]') as HTMLInputElement;
const selects = () => createWrapper(dialog()).findAllSelects();

beforeEach(() => {
  generator.estimate = null;
  generator.suggestions = [];
  generator.generateFromPrompt.mockReset().mockResolvedValue('job-1');
  generator.generateFromConfig.mockReset().mockResolvedValue('job-2');
  versions.fetchVersion.mockReset().mockImplementation(async (name: string) => ({
    custom: name === 'lending' ? JSON.stringify({ classes: [{ $id: 'Payslip' }, { $id: 'Invoice' }] }) : JSON.stringify({ classes: [] }),
    default: '{}',
  }));
  testSets.reply = () => Promise.resolve({ data: { getTestSets: SETS } });
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Generate synthetic documents dialog under fr-CA', () => {
  it('takes the dialog and the description mode, with and without an estimate, from the catalog', async () => {
    renderModal();
    await screen.findByText(/⟦What should the generator base documents on\?⟧/);
    expect(screen.getByText(/⟦Generate labeled synthetic documents/)).toBeTruthy();
    expect(
      screen.getByText(/⟦Generation uses Amazon Bedrock and incurs cost proportional to the document count and quality\.⟧/),
    ).toBeTruthy();
    expect(outside()).toEqual([]);

    generator.estimate = ESTIMATE;
    fireEvent.change(countInput(), { target: { value: '6' } });
    await screen.findByText(/quality\. Estimated ⟧/);
    expect(outside()).toEqual([]);
  });

  it('takes the field errors from the catalog', async () => {
    testSets.reply = () => Promise.resolve({ data: { getTestSets: [{ id: 'invoices', name: 'Invoices', status: 'COMPLETED' }] } });
    renderModal();
    await screen.findByText(/⟦What should the generator base documents on\?⟧/);
    const name = screen.getByPlaceholderText(/⟦New test set name/);
    fireEvent.change(name, { target: { value: 'Bad name!' } });
    await screen.findByText(/⟦Letters, numbers, spaces, hyphens, and underscores only/);
    expect(outside()).toEqual([]);
    await waitFor(() =>
      expect(createWrapper(dialog()).findRadioGroup()!.findButtons()[1].findNativeInput().getElement()).toHaveProperty('disabled', false),
    );
    fireEvent.change(name, { target: { value: 'Invoices' } });
    await screen.findByText(/⟦A test set with this name already exists/);
    fireEvent.change(countInput(), { target: { value: '99' } });
    await screen.findByText(/⟦Enter a whole number from ⟧/);
    expect(outside()).toEqual([]);
  });

  it('takes the scenario suggestions from the catalog', async () => {
    generator.suggestions = SUGGESTIONS;
    renderModal();
    await screen.findByText(/⟦What should the generator base documents on\?⟧/);
    fireEvent.click(screen.getByRole('button', { name: /⟦Suggest⟧/ }));
    await screen.findByText(/⟦Suggestions \(click to use\):⟧/);
    expect(outside()).toEqual([]);
  });

  it('takes the configuration mode, its drop-downs and their empty and loading states from the catalog', async () => {
    renderModal();
    await screen.findByText(/⟦What should the generator base documents on\?⟧/);
    act(() => createWrapper(dialog()).findTiles()!.findItemByValue('config')!.findNativeInput().click());
    await screen.findByText(/⟦Select a configuration profile first⟧/);
    expect(outside()).toEqual([]);

    act(() => selects()[0].openDropdown());
    expect(outside()).toEqual([]);
    act(() => selects()[0].selectOptionByValue('lending'));
    await waitFor(() => expect(versions.fetchVersion).toHaveBeenCalledWith('lending'));
    await screen.findByText(/⟦Select a document class⟧/);
    act(() => selects()[1].openDropdown());
    await screen.findByText('Invoice');
    expect(outside()).toEqual([]);
    act(() => selects()[1].selectOptionByValue('Invoice'));

    // A profile with no class.
    act(() => selects()[0].openDropdown());
    act(() => selects()[0].selectOptionByValue('empty-profile'));
    await waitFor(() => expect(versions.fetchVersion).toHaveBeenCalledWith('empty-profile'));
    await waitFor(() => expect(selects()[1].findTrigger().getElement().textContent).toMatch(/⟦Select a document class⟧/));
    act(() => selects()[1].openDropdown());
    await screen.findByText(/⟦No document classes in this profile⟧/);
    expect(outside()).toEqual([]);

    // Classes still loading.
    versions.fetchVersion.mockImplementation(() => new Promise(() => undefined));
    act(() => selects()[0].openDropdown());
    act(() => selects()[0].selectOptionByValue('lending'));
    act(() => selects()[1].openDropdown());
    await screen.findByText(/⟦Loading document classes⟧/);
    expect(outside()).toEqual([]);
  });

  it('takes the existing-set destination, its empty and loading states and the load warning from the catalog', async () => {
    renderModal({ initialDestination: { testSetId: 'invoices', label: 'Invoices' } });
    await screen.findByText('Invoices');
    act(() => selects()[0].openDropdown());
    await screen.findByText('W2 Synthetic');
    expect(outside()).toEqual([]);
    cleanup();

    testSets.reply = () => Promise.resolve({ data: { getTestSets: [] } });
    renderModal({ initialDestination: { testSetId: 'invoices', label: 'Invoices' } });
    await screen.findByText(/⟦Add to existing test set⟧/);
    act(() => selects()[0].openDropdown());
    await screen.findByText(/⟦No completed test sets⟧/);
    expect(outside()).toEqual([]);
    cleanup();

    testSets.reply = () => new Promise(() => undefined);
    renderModal({ initialDestination: { testSetId: 'invoices', label: 'Invoices' } });
    act(() => selects()[0].openDropdown());
    await screen.findByText(/⟦Loading test sets⟧/);
    expect(outside()).toEqual([]);
    cleanup();

    testSets.reply = () => Promise.reject(new Error('network'));
    renderModal();
    await screen.findByText(/⟦Could not load existing test sets/);
    expect(outside()).toEqual([]);
  });

  it('takes a failed start from the catalog, keeps a generator reason as it came, and follows a switch to English', async () => {
    generator.generateFromPrompt.mockRejectedValue(
      new UiError(
        { id: 'testStudio.syntheticGenerator.requestFailed', defaultMessage: 'Generation request failed ({status})' },
        { status: 500 },
      ),
    );
    const view = renderModal();
    await screen.findByText(/⟦What should the generator base documents on\?⟧/);
    fireEvent.change(screen.getByPlaceholderText(/⟦e\.g\. Employee payslips/), { target: { value: 'Payslips' } });
    fireEvent.change(screen.getByPlaceholderText(/⟦New test set name/), { target: { value: 'Payslip' } });
    await act(async () => fireEvent.click(screen.getByRole('button', { name: /⟦Generate⟧/ })));
    await screen.findByText(/⟦Generation request failed \(⟧500⟦\)⟧/);
    expect(screen.getByText(/⟦Generation failed⟧/)).toBeTruthy();
    expect(outside()).toEqual([]);

    view.setLocale('en');
    await screen.findByText('Generation request failed (500)');

    view.setLocale('fr-CA');
    generator.generateFromPrompt.mockRejectedValue(new Error('Quota exceeded'));
    await screen.findByText(/⟦Generate⟧/);
    await act(async () => fireEvent.click(screen.getByRole('button', { name: /⟦Generate⟧/ })));
    await screen.findByText('Quota exceeded');
    expect(outside()).toEqual([]);
  });
});

/** The review rows the create wizard shows for the form. */
const Summary = ({ destination }: { destination?: { testSetId: string; label: string } }) => {
  const form = useGenerateSyntheticForm({
    active: true,
    initialMode: 'config',
    initialVersion: 'lending',
    initialDestination: destination,
  });
  return (
    <div data-testid="summary">
      <KeyValuePairs columns={2} items={form.summary} />
    </div>
  );
};
const PromptSummary = () => {
  const form = useGenerateSyntheticForm({ active: true });
  return (
    <div data-testid="summary">
      <KeyValuePairs columns={2} items={form.summary} />
    </div>
  );
};

describe('the generation review summary under fr-CA', () => {
  it('takes the description-mode rows, the new destination and the estimate from the catalog', async () => {
    generator.estimate = ESTIMATE;
    renderWithIntl(<PromptSummary />, FR_CA);
    const summary = await screen.findByTestId('summary');
    await screen.findByText(/⟦ · ~⟧/);
    expect(screen.getByText(/⟦New test set "⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦Faster⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦Off⟧/)).toBeTruthy();
    expect(outside(summary)).toEqual([]);
  });

  it('takes the configuration-mode rows, the existing destination and the pending estimate from the catalog', async () => {
    renderWithIntl(<Summary destination={{ testSetId: 'invoices', label: 'Invoices' }} />, FR_CA);
    const summary = await screen.findByTestId('summary');
    await screen.findByText(/⟦Add to "⟧/);
    expect(screen.getByText(/⟦calculating…⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦Configuration profile⟧/)).toBeTruthy();
    expect(outside(summary)).toEqual([]);
  });
});
