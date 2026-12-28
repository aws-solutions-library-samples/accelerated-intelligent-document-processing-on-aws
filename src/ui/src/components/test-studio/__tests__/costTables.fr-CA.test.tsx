// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The cost tables of the results page and of the page comparing test runs under fr-CA, with the real
 * catalog: the Context column and each subtotal row name the processing phase with the document page's
 * phase labels (`common/phase-labels.ts`), and a phase those labels do not know stays as metered.
 */

import { screen, within } from '@testing-library/react';
import React from 'react';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

import frCA from '../../../i18n/fr-CA.json';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../hooks/use-configuration-versions', () => ({ default: () => ({ versions: [] }) }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => ({ groups: [] }) }));
vi.mock('../../../contexts/app', () => ({ default: () => ({ addTestRun: () => {} }) }));

import { compareTestRuns, getTestRun } from '../../../graphql/generated';
import TestComparison from '../TestComparison';
import TestResults from '../TestResults';

const FR = frCA as Record<string, { message: string }>;
const fr = (id: string): string => FR[id].message;
const EVALUATION = fr('documents.estimatedCost.phase.evaluation');
const ASSESSMENT = fr('documents.estimatedCost.phase.assessment');
/** A phase the labels do not know, such as one a later release meters. */
const UNKNOWN_PHASE = 'FuturePhase';
const subtotal = (id: string, phase: string): string => fr(id).replace('{context}', phase);

const COST_BREAKDOWN = {
  Evaluation: { 'bedrock/claude_inputTokens': { estimated_cost: 0.002, unit_cost: 0.000003, value: '700', unit: 'inputTokens' } },
  Assessment: { 'bedrock/claude_outputTokens': { estimated_cost: 0.003, unit_cost: 0.000015, value: '200', unit: 'outputTokens' } },
  [UNKNOWN_PHASE]: { 'acme/scan_widgets': { estimated_cost: 0.001, unit_cost: 0.001, value: '1', unit: 'widgets' } },
};

const RUN = {
  testRunId: 'invoices-20260101-120000',
  testSetName: 'invoices',
  testSetId: 'set-1',
  status: 'COMPLETE',
  completedFiles: 2,
  filesCount: 2,
  totalCost: 0.006,
  costBreakdown: JSON.stringify(COST_BREAKDOWN),
};

/** The table holding `text` in one of its cells. */
const tableWith = (text: string): HTMLElement => {
  const table = screen.getAllByText(text, { selector: 'td, td *' })[0].closest('table');
  if (!table) throw new Error(`no table holds ${text}`);
  return table;
};
/** The first cell of each body row of `table`. */
const firstCells = (table: HTMLElement): string[] =>
  within(table)
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('cell')[0]?.textContent ?? '');

afterEach(() => {
  graphql.mockReset();
});

describe('the results page cost table under fr-CA', () => {
  it('names each phase in the Context column and on its subtotal row, and an unknown phase as metered', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      query === getTestRun ? { data: { getTestRun: RUN } } : { data: { getTestSets: [] } },
    );
    renderWithIntl(<TestResults testRunId={RUN.testRunId} />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'] });

    const total = subtotal('testStudio.results.cost.subtotal', EVALUATION);
    await screen.findByText(total);
    const table = tableWith(total);
    // Rows still group and sort on the metered phase: Assessment, Evaluation, then FuturePhase.
    expect(firstCells(table).filter(Boolean)).toEqual([ASSESSMENT, EVALUATION, UNKNOWN_PHASE]);
    expect(within(table).getByText(subtotal('testStudio.results.cost.subtotal', ASSESSMENT))).toBeTruthy();
    expect(within(table).getByText(subtotal('testStudio.results.cost.subtotal', UNKNOWN_PHASE))).toBeTruthy();
  });
});

describe('the comparison page cost tables under fr-CA', () => {
  it('names each phase in the cost and usage tables and on the subtotal rows, and an unknown phase as metered', async () => {
    const run = (context: string) => ({
      status: 'COMPLETE',
      testSetName: 'invoices',
      context,
      totalCost: 0.006,
      costBreakdown: COST_BREAKDOWN,
    });
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      query === compareTestRuns
        ? { data: { compareTestRuns: { configs: [], metrics: JSON.stringify({ 'run-a': run('baseline'), 'run-b': run('tuned') }) } } }
        : { data: {} },
    );
    renderWithIntl(
      <MemoryRouter>
        <TestComparison preSelectedTestRunIds={['run-a', 'run-b']} />
      </MemoryRouter>,
      { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'] },
    );

    // The component pauses 500 ms after the response to show 100% progress.
    const total = subtotal('testStudio.comparison.cost.subtotal', EVALUATION);
    await screen.findByText(total, undefined, { timeout: 3000 });
    const cost = tableWith(total);
    expect(firstCells(cost).filter(Boolean)).toEqual([ASSESSMENT, EVALUATION, UNKNOWN_PHASE]);
    expect(within(cost).getByText(subtotal('testStudio.comparison.cost.subtotal', ASSESSMENT))).toBeTruthy();
    expect(within(cost).getByText(subtotal('testStudio.comparison.cost.subtotal', UNKNOWN_PHASE))).toBeTruthy();

    // The usage table lists the same phases, with no subtotal rows.
    const usage = screen
      .getAllByRole('table')
      .find((table) => table !== cost && within(table).queryAllByText(UNKNOWN_PHASE, { selector: 'td, td *' }).length > 0);
    if (!usage) throw new Error('no usage table');
    expect(firstCells(usage)).toEqual([ASSESSMENT, EVALUATION, UNKNOWN_PHASE]);
  });
});
