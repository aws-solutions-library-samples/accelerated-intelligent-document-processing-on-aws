// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The cost tables of the results page and of the page comparing test runs under fr-CA, with the real
 * catalog: the Context column and each subtotal row name the processing phase with the document page's
 * phase labels (`common/phase-labels.ts`), the Unit column names the unit with its pricing unit labels
 * (`common/pricing-unit-labels.ts`), and a phase or unit those labels do not know stays as metered.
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
const INPUT_TOKENS = fr('common.pricingUnit.inputTokens');
const OUTPUT_TOKENS = fr('common.pricingUnit.outputTokens');
/** A phase and a unit the labels do not know, such as ones a later release meters. */
const UNKNOWN_PHASE = 'FuturePhase';
const UNKNOWN_UNIT = 'widgets';
const subtotal = (id: string, phase: string): string => fr(id).replace('{context}', phase);

const COST_BREAKDOWN = {
  Evaluation: { 'bedrock/claude_inputTokens': { estimated_cost: 0.002, unit_cost: 0.000003, value: '700', unit: 'inputTokens' } },
  Assessment: { 'bedrock/claude_outputTokens': { estimated_cost: 0.003, unit_cost: 0.000015, value: '200', unit: 'outputTokens' } },
  [UNKNOWN_PHASE]: { [`acme/scan_${UNKNOWN_UNIT}`]: { estimated_cost: 0.001, unit_cost: 0.001, value: '1', unit: UNKNOWN_UNIT } },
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

// Every row in this order: the rows still group and sort on the metered phase.
const PHASES = [ASSESSMENT, EVALUATION, UNKNOWN_PHASE];
const UNITS = [OUTPUT_TOKENS, INPUT_TOKENS, UNKNOWN_UNIT];
const CONTEXT_COLUMN = 0;
const UNIT_COLUMN = 2;

/** The table holding `text` in one of its cells. */
const tableWith = (text: string): HTMLElement => {
  const table = screen.getAllByText(text, { selector: 'td, td *' })[0].closest('table');
  if (!table) throw new Error(`no table holds ${text}`);
  return table;
};
/** The non-empty cells of one column of `table`'s body rows: subtotal and total rows leave Context and Unit empty. */
const column = (table: HTMLElement, index: number): string[] =>
  within(table)
    .getAllByRole('row')
    .slice(1)
    .map((row) => within(row).getAllByRole('cell')[index]?.textContent ?? '')
    .filter(Boolean);

afterEach(() => {
  graphql.mockReset();
});

describe('the results page cost table under fr-CA', () => {
  it('names each phase and unit, and an unknown phase or unit as metered', async () => {
    graphql.mockImplementation(async ({ query }: { query: string }) =>
      query === getTestRun ? { data: { getTestRun: RUN } } : { data: { getTestSets: [] } },
    );
    renderWithIntl(<TestResults testRunId={RUN.testRunId} />, { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'] });

    const total = subtotal('testStudio.results.cost.subtotal', EVALUATION);
    await screen.findByText(total);
    const table = tableWith(total);
    expect(column(table, CONTEXT_COLUMN)).toEqual(PHASES);
    expect(column(table, UNIT_COLUMN)).toEqual(UNITS);
    expect(within(table).getByText(subtotal('testStudio.results.cost.subtotal', ASSESSMENT))).toBeTruthy();
    expect(within(table).getByText(subtotal('testStudio.results.cost.subtotal', UNKNOWN_PHASE))).toBeTruthy();
  });
});

describe('the comparison page cost tables under fr-CA', () => {
  it('names each phase and unit in the cost and usage tables, and an unknown phase or unit as metered', async () => {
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
    expect(column(cost, CONTEXT_COLUMN)).toEqual(PHASES);
    expect(column(cost, UNIT_COLUMN)).toEqual(UNITS);
    expect(within(cost).getByText(subtotal('testStudio.comparison.cost.subtotal', ASSESSMENT))).toBeTruthy();
    expect(within(cost).getByText(subtotal('testStudio.comparison.cost.subtotal', UNKNOWN_PHASE))).toBeTruthy();

    // The usage table lists the same phases and units, with no subtotal rows.
    const usage = screen
      .getAllByRole('table')
      .find((table) => table !== cost && within(table).queryAllByText(UNKNOWN_PHASE, { selector: 'td, td *' }).length > 0);
    if (!usage) throw new Error('no usage table');
    expect(column(usage, CONTEXT_COLUMN)).toEqual(PHASES);
    expect(column(usage, UNIT_COLUMN)).toEqual(UNITS);
  });
});
