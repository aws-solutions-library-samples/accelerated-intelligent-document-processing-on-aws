// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The abort and delete dialogs of the Test Studio list of test runs, under `fr-CA` from the
 * marked catalog: every text they show comes from the catalog, apart from the runs' own ids and
 * test set names and Cloudscape's French built-ins. Their plurals keep the English they had,
 * at 1 and 2 for every dialog and at 0 for the delete dialogs (the abort dialog shows no count at
 * 0: it says none of the runs can be aborted, which is its own test).
 */

import React from 'react';
import { render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import AbortTestModal from '../AbortTestModal';
import DeleteTestModal from '../DeleteTestModal';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const RUNNING = { testRunId: 'invoices-20261203-101010', testSetName: 'invoices', status: 'RUNNING' };
const QUEUED = { testRunId: 'invoices-20261203-111111', testSetName: 'invoices', status: 'QUEUED' };
const DONE = { testRunId: 'invoices-20261201-090000', testSetName: 'invoices', status: 'COMPLETE' };

/** Fixture data, and Cloudscape's own French built-ins: the alerts' icons. */
const ALLOWED = [RUNNING.testRunId, QUEUED.testRunId, DONE.testRunId, 'invoices', 'Avertissement', 'Erreur'];

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

const noop = () => undefined;

const openDialog = (): HTMLElement => {
  const dialog = screen.getByRole('dialog');
  return dialog;
};

describe('the abort dialog under fr-CA', () => {
  it('takes every text from the catalog when some runs can be aborted and some cannot', async () => {
    renderWithIntl(<AbortTestModal visible onDismiss={noop} onConfirm={noop} selectedItems={[RUNNING, QUEUED, DONE]} />, FR_CA);
    expect(await screen.findByText(/⟦Abort Test Runs⟧/)).toBeTruthy();
    const dialog = openDialog();
    // The statuses read as the Status column shows them: from the catalog too.
    expect(dialog.textContent).toContain('⟦QUEUED⟧');
    expect(dialog.textContent).toContain('⟦RUNNING⟧');
    expect(dialog.textContent).toContain('⟦Abort (⟧2⟦)⟧');
    expect(textOutsideCatalog(dialog, { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });

  it('takes every text from the catalog when none of the runs can be aborted', async () => {
    renderWithIntl(<AbortTestModal visible onDismiss={noop} onConfirm={noop} selectedItems={[DONE]} />, FR_CA);
    expect(await screen.findByText(/⟦None of the selected test runs can be aborted/)).toBeTruthy();
    expect(textOutsideCatalog(openDialog(), { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });
});

describe('the delete dialog under fr-CA', () => {
  it('takes every text from the catalog', async () => {
    renderWithIntl(<DeleteTestModal visible onDismiss={noop} onConfirm={noop} selectedItems={[RUNNING, DONE]} itemType="testRun" />, FR_CA);
    expect(await screen.findByText(/⟦Confirm Delete⟧/)).toBeTruthy();
    expect(textOutsideCatalog(openDialog(), { allowed: ALLOWED, attributes: ['aria-label'] })).toEqual([]);
  });
});

describe('the delete dialog for test sets under fr-CA', () => {
  it('takes every text from the catalog', async () => {
    const sets = [
      { id: 's1', name: 'invoices', filePattern: '*.pdf' },
      { id: 's2', name: 'receipts', filePattern: '*.png' },
    ];
    renderWithIntl(<DeleteTestModal visible onDismiss={noop} onConfirm={noop} selectedItems={sets} itemType="testSet" />, FR_CA);
    expect(await screen.findByText(/⟦Confirm Delete⟧/)).toBeTruthy();
    expect(openDialog().textContent).toContain('⟦Are you sure you want to delete the following test sets?⟧');
    expect(textOutsideCatalog(openDialog(), { allowed: [...ALLOWED, 'receipts', '*.pdf', '*.png'], attributes: ['aria-label'] })).toEqual(
      [],
    );
  });
});

describe('the plurals keep their English', () => {
  it.each([
    [1, 'Are you sure you want to abort the following test run?', '1 test run cannot be aborted'],
    [2, 'Are you sure you want to abort the following test runs?', '2 test runs cannot be aborted'],
  ])('abort, %i run(s) of each kind', (count, question, warning) => {
    const abortable = [RUNNING, QUEUED].slice(0, count);
    const finished = [DONE, { ...DONE, testRunId: 'invoices-20261201-080000' }].slice(0, count);
    render(<AbortTestModal visible onDismiss={noop} onConfirm={noop} selectedItems={[...abortable, ...finished]} />, {
      wrapper: English,
    });
    const text = openDialog().textContent ?? '';
    expect(text).toContain(question);
    expect(text).toContain(`${warning} (only QUEUED or RUNNING test runs can be aborted).`);
    expect(text).toContain(`Abort (${count})`);
  });

  it('abort, no run that can be aborted', () => {
    render(<AbortTestModal visible onDismiss={noop} onConfirm={noop} selectedItems={[DONE]} />, { wrapper: English });
    const text = openDialog().textContent ?? '';
    expect(text).toContain('None of the selected test runs can be aborted. Only test runs with status QUEUED or RUNNING can be aborted.');
    expect(screen.getByRole('button', { name: 'Abort' })).toBeTruthy();
  });

  it.each([
    [0, 'Are you sure you want to delete the following test runs?'],
    [1, 'Are you sure you want to delete the following test run?'],
    [2, 'Are you sure you want to delete the following test runs?'],
  ])('delete, %i run(s)', (count, question) => {
    render(
      <DeleteTestModal visible onDismiss={noop} onConfirm={noop} selectedItems={[RUNNING, QUEUED].slice(0, count)} itemType="testRun" />,
      {
        wrapper: English,
      },
    );
    expect(openDialog().textContent).toContain(question);
  });

  it.each([
    [0, 'Are you sure you want to delete the following test sets?'],
    [1, 'Are you sure you want to delete the following test set?'],
    [2, 'Are you sure you want to delete the following test sets?'],
  ])('delete, %i set(s)', (count, question) => {
    const sets = [
      { id: 's1', name: 'invoices', filePattern: '*.pdf' },
      { id: 's2', name: 'receipts', filePattern: '*.png' },
    ].slice(0, count);
    render(<DeleteTestModal visible onDismiss={noop} onConfirm={noop} selectedItems={sets} itemType="testSet" />, { wrapper: English });
    expect(openDialog().textContent).toContain(question);
  });
});
