// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The error-burndown chart on a large set.
 *
 * estimateReviewEffort caps the burndown at MAX_BURNDOWN_POINTS (500): past that it
 * sends evenly spaced review depths, always including 0, the whole set and
 * docsToReview. The chart must place those points by their value, so the x axis is
 * numeric — a category axis draws unequal gaps as equal ones — and must plot every
 * point it was sent, endpoints included, with the target line on one of them.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import React from 'react';
import { IntlProvider } from 'react-intl';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const graphql = vi.fn();
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({ estimateReviewEffort: 'estimateReviewEffort' }));

// jsdom has no layout, so the real chart draws nothing; record what it was given.
const chartProps: Record<string, Record<string, unknown>[]> = {};
vi.mock('recharts', () => {
  const recorder = (name: string) => {
    const Recorded = (props: Record<string, unknown>): React.ReactElement => {
      (chartProps[name] ??= []).push(props);
      return <div data-testid={`chart-${name}`}>{props.children as React.ReactNode}</div>;
    };
    Recorded.displayName = name;
    return Recorded;
  };
  return {
    CartesianGrid: recorder('CartesianGrid'),
    Line: recorder('Line'),
    LineChart: recorder('LineChart'),
    ReferenceLine: recorder('ReferenceLine'),
    ResponsiveContainer: recorder('ResponsiveContainer'),
    Tooltip: recorder('Tooltip'),
    XAxis: recorder('XAxis'),
    YAxis: recorder('YAxis'),
  };
});

const English = ({ children }: { children: React.ReactNode }) => (
  <IntlProvider locale="en" defaultLocale="en">
    {children}
  </IntlProvider>
);

// Imported after the mocks, which vitest hoists.
import ReviewEffortModal, { type ReviewEffortEstimate } from '../ReviewEffortModal';

const TOTAL_DOCS = 10_000_000;
const CAP = 500;
// Off the even grid, as the server sends it: the grid point nearest it is replaced.
// The grid mirrors confidence_curve._burndown_depths only to give a realistic uneven
// series; nothing asserted below depends on the server's exact spacing.
const DOCS_TO_REVIEW = 1_234_567;

const sampledBurndown = (): ReviewEffortEstimate['burndown'] => {
  const last = CAP - 1;
  const depths = Array.from({ length: CAP }, (_, i) => Math.round((i * TOTAL_DOCS) / last));
  let nearest = 1;
  for (let i = 1; i < last; i += 1) {
    if (Math.abs(depths[i] - DOCS_TO_REVIEW) < Math.abs(depths[nearest] - DOCS_TO_REVIEW)) nearest = i;
  }
  depths[nearest] = DOCS_TO_REVIEW;
  return depths.map((docsReviewed) => ({
    docsReviewed,
    residualErrorPct: 40 * (1 - docsReviewed / TOTAL_DOCS) ** 2,
    cutoff: docsReviewed === 0 ? null : 0.5,
  }));
};

const estimate = (): ReviewEffortEstimate => ({
  testSetId: 'large-set',
  targetAccuracy: 99,
  curveSource: 'config',
  docsToReview: DOCS_TO_REVIEW,
  docsToReviewLow: 1_000_000,
  docsToReviewHigh: 1_500_000,
  totalDocs: TOTAL_DOCS,
  sampledDocs: 200,
  inspectedDocs: 200,
  setDocs: TOTAL_DOCS,
  wholeSetInspected: false,
  impliedCutoff: 0.5,
  residualError: 0.01,
  baselineError: 0.4,
  effortMinutes: 1000,
  effortMinutesPerDoc: 1,
  estimateConfidence: 'measured',
  auditSampleSize: 30,
  recommendReviewAll: false,
  calibration: {
    reliable: true,
    degenerate: false,
    overconfident: false,
    undiscriminating: false,
    totalObservations: 600,
    binCoverage: 8,
    ece: 0.03,
    auroc: 0.85,
  },
  burndown: sampledBurndown(),
  reliabilityTable: [],
});

describe('ReviewEffortModal burndown chart on a sampled series', () => {
  beforeEach(() => {
    graphql.mockReset();
    for (const key of Object.keys(chartProps)) delete chartProps[key];
  });

  it('plots every sampled point by value, endpoints and target included', async () => {
    graphql.mockResolvedValue({ data: { estimateReviewEffort: estimate() } });
    render(<ReviewEffortModal visible testSetId="large-set" onDismiss={() => {}} onContinue={() => {}} onReviewDocuments={() => {}} />, {
      wrapper: English,
    });
    await waitFor(() => expect(graphql).toHaveBeenCalled());
    await screen.findByText(/^large-set · /);
    fireEvent.click(screen.getByText(/Show the math/));
    await screen.findByText('Error burndown');

    const data = chartProps.LineChart.at(-1)?.data as { docs: number; error: number }[];
    expect(data).toHaveLength(CAP);
    expect(data[0].docs).toBe(0);
    expect(data[data.length - 1].docs).toBe(TOTAL_DOCS);
    expect(data[0].error).toBe(40);
    expect(data[data.length - 1].error).toBe(0);

    const xAxis = chartProps.XAxis.at(-1);
    expect(xAxis?.type).toBe('number');
    expect(xAxis?.dataKey).toBe('docs');
    expect(xAxis?.domain).toEqual([0, 'dataMax']);

    // Straight segments: the residual is linear between the plotted depths.
    expect(chartProps.Line.at(-1)?.type).toBe('linear');

    const target = chartProps.ReferenceLine.at(-1);
    expect(target?.x).toBe(DOCS_TO_REVIEW);
    expect(data.some((p) => p.docs === DOCS_TO_REVIEW)).toBe(true);
  });
});
