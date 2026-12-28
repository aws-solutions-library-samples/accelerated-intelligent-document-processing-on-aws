// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The Set up team annotation dialog (ReviewEffortModal) under `fr-CA`, rendered from the
 * marked catalog: every text it shows comes from the catalog, apart from fixture data (the
 * set's id, a configuration name), the numbers and percentages `Intl` formats, and
 * Cloudscape's own French built-ins. Checked in each estimate confidence (rough, partly
 * measured, measured, unreliable), each strategy, the three calibration warnings, each curve
 * note, the Show the math section with its chart labels, both errors, and the nothing to review
 * states (whole set, and a partial sample of known and unknown size).
 *
 * recharts draws nothing in jsdom, so the chart's labels are read from the props it was given.
 */
import React from 'react';
import { fireEvent, screen } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';
import { formatFixed, formatNumber, formatPercent } from '../../../i18n/format';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const { graphql } = vi.hoisted(() => ({ graphql: vi.fn() }));
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({ estimateReviewEffort: 'estimateReviewEffort' }));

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

import ReviewEffortModal, { type ReviewEffortEstimate } from '../ReviewEffortModal';

const FR = 'fr-CA';

const estimate = (extra: Partial<ReviewEffortEstimate> = {}): ReviewEffortEstimate => ({
  testSetId: 'lending-set',
  targetAccuracy: 99,
  configVersion: 'lending-cfg',
  curveSource: 'revision',
  docsToReview: 1200,
  docsToReviewLow: 1000,
  docsToReviewHigh: 1500,
  totalDocs: 5000,
  sampledDocs: 300,
  inspectedDocs: 300,
  setDocs: 5000,
  wholeSetInspected: true,
  impliedCutoff: 0.62,
  residualError: 0.01,
  baselineError: 0.123,
  effortMinutes: 750,
  effortMinutesPerDoc: 0.5,
  estimateConfidence: 'measured',
  auditSampleSize: 30,
  recommendReviewAll: false,
  calibration: {
    reliable: true,
    degenerate: true,
    overconfident: true,
    undiscriminating: true,
    totalObservations: 1500,
    binCoverage: 8,
    ece: 0.031,
    auroc: 0.52,
  },
  burndown: [
    { docsReviewed: 0, residualErrorPct: 12.3 },
    { docsReviewed: 1200, residualErrorPct: 1 },
    { docsReviewed: 5000, residualErrorPct: 0 },
  ],
  reliabilityTable: [{ binStart: 0.5, binEnd: 0.6, observations: 1200, observedAccuracy: 0.81, blendedAccuracy: 0.8 }],
  ...extra,
});

/** Every number the dialog shows, formatted as `Intl` formats it for fr-CA: digits, not text. */
const numbers = (e: ReviewEffortEstimate): string[] => [
  e.testSetId,
  e.configVersion ?? '',
  ...[e.docsToReview, e.docsToReviewLow, e.docsToReviewHigh, e.totalDocs, e.sampledDocs ?? 0, e.inspectedDocs ?? 0, e.setDocs ?? 0].map(
    (n) => formatNumber(n, FR),
  ),
];

/** Cloudscape's own French built-ins: Alert status labels, the Modal close button, the slider. */
const CLOUDSCAPE = ['Informations', 'Avertissement', 'Erreur', 'Réussi', 'Succès', 'Fermer le modal', 'Fermer la boîte de dialogue'];

const outside = (extra: string[] = []) =>
  textOutsideCatalog(document.body, { allowed: [...CLOUDSCAPE, ...extra], attributes: ['aria-label'] });

const FR_CA = { locale: FR, enabledLocales: ['en', FR], messages: markedCatalog() } as const;

const open = async (e: ReviewEffortEstimate | null) => {
  graphql.mockResolvedValue({ data: { estimateReviewEffort: e } });
  renderWithIntl(
    <ReviewEffortModal visible testSetId="lending-set" onDismiss={() => {}} onContinue={() => {}} onReviewDocuments={() => {}} />,
    FR_CA,
  );
  await screen.findByText('⟦Set up team annotation⟧');
};

beforeEach(() => {
  graphql.mockReset();
  for (const key of Object.keys(chartProps)) delete chartProps[key];
});

afterEach(() => {
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Set up team annotation dialog under fr-CA', () => {
  it.each([
    ['prior', /⟦Rough estimate — nothing measured on this set yet⟧/],
    ['partially-measured', /⟦Partly measured⟧/],
    ['measured', /⟦Measured on this set⟧/],
    ['unreliable', /⟦Confidence is not reliable on this set⟧/],
  ])('takes the %s estimate, its warnings and each strategy from the catalog', async (confidence, banner) => {
    const e = estimate({ estimateConfidence: confidence });
    await open(e);
    await screen.findByText(banner);
    expect(screen.getByText(/⟦Confidence barely varies across this set⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦Model is overconfident on this set⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦ is a coin flip\), so reviewing/)).toBeInTheDocument();
    const shown = [
      ...numbers(e),
      formatFixed(0.52, FR, 2),
      formatFixed(0.5, FR, 1),
      formatPercent(0.123, FR, { fractionDigits: 1 }),
      formatPercent(0.99, FR, { fractionDigits: 1 }),
      formatPercent(0.877, FR, { fractionDigits: 1 }),
      formatFixed(750 / 60, FR, 1),
    ];
    expect(outside(shown)).toEqual([]);

    // Each strategy changes the figures under the tiles.
    fireEvent.click(screen.getByText('⟦Review everything⟧'));
    // The effort figure now prices the whole set: ≈42 hrs.
    expect((await screen.findAllByText(`⟦≈⟧${formatFixed(2500 / 60, FR, 0)}⟦ hrs⟧`)).length).toBeGreaterThan(0);
    expect(outside([...shown, formatPercent(1, FR, { fractionDigits: 1 }), formatFixed(2500 / 60, FR, 0)])).toEqual([]);
    fireEvent.click(screen.getByText('⟦Accept machine labels as-is⟧'));
    expect(screen.queryByText('⟦Audit sample⟧')).toBeNull();
    expect(outside([...shown, formatFixed(2500 / 60, FR, 0)])).toEqual([]);
  });

  it('takes the Show the math section, its chart labels and the reliability facts from the catalog', async () => {
    const e = estimate({ wholeSetInspected: false, inspectedDocs: 300, setDocs: 5000 });
    await open(e);
    fireEvent.click(await screen.findByText('⟦Show the math — target a specific label accuracy⟧'));
    await screen.findByText('⟦Error burndown⟧');
    expect(screen.getByText(/⟦ observations⟧⟦ across ⟧/)).toBeInTheDocument();
    expect(screen.getByText(/⟦sampled ⟧/)).toBeInTheDocument();
    const shown = [
      ...numbers(e),
      formatFixed(0.5, FR, 1),
      formatFixed(0.6, FR, 1),
      formatNumber(1500, FR),
      formatFixed(0.031, FR, 3),
      formatFixed(0.52, FR, 3),
      formatFixed(0.62, FR, 2),
      formatPercent(0.81, FR, { fractionDigits: 1 }),
      formatPercent(0.8, FR, { fractionDigits: 1 }),
      formatPercent(0.123, FR, { fractionDigits: 1 }),
      formatPercent(0.99, FR, { fractionDigits: 1 }),
      formatPercent(0.877, FR, { fractionDigits: 1 }),
      formatPercent(0.99, FR, { fractionDigits: { minimum: 0, maximum: 1 } }),
      formatPercent(0.95, FR, { fractionDigits: { minimum: 0, maximum: 1 } }),
      formatPercent(0.9, FR, { fractionDigits: { minimum: 0, maximum: 1 } }),
      formatPercent(1, FR, { fractionDigits: { minimum: 0, maximum: 1 } }),
      formatFixed(750 / 60, FR, 1),
      formatFixed(2500 / 60, FR, 0),
      formatFixed(0.52, FR, 2),
      formatFixed(0.5, FR, 1),
    ];
    expect(outside(shown)).toEqual([]);

    // The chart's axis labels, tooltip and target line, as recharts was given them.
    const xLabel = (chartProps.XAxis.at(-1)?.label as { value: string }).value;
    const yLabel = (chartProps.YAxis.at(-1)?.label as { value: string }).value;
    const target = (chartProps.ReferenceLine.at(-1)?.label as { value: string }).value;
    const tooltip = chartProps.Tooltip.at(-1) as {
      formatter: (v: number) => [string, string];
      labelFormatter: (l: number) => string;
    };
    expect(xLabel).toBe('⟦documents reviewed⟧');
    expect(yLabel).toBe('⟦est. error %⟧');
    expect(target).toBe(`${formatNumber(1200, FR)}⟦ docs → target⟧`);
    const [value, series] = tooltip.formatter(12.3);
    expect(value).toBe(formatPercent(0.123, FR, { fractionDigits: { minimum: 0, maximum: 2 } }));
    expect(series).toBe('⟦Est. remaining error⟧');
    expect(tooltip.labelFormatter(1200)).toBe(`${formatNumber(1200, FR)}⟦ documents reviewed⟧`);
  });

  it.each([
    [{ curveSource: 'config', confidenceFingerprint: 'abc' }, /⟦No observations yet for the current model/],
    [
      { curveSource: 'config', confidenceFingerprintSource: 'mixed-revisions' },
      /⟦This set's labels were drafted under several revisions of "⟧/,
    ],
    [{ curveSource: 'config', confidenceFingerprintSource: 'partial' }, /⟦Some of this set's labels were drafted before revision tracking/],
    [{ curveSource: 'config' }, /⟦" \(pooled across its revisions\).⟧/],
    [{ curveSource: 'aggregate' }, /⟦No curve measured yet for configuration "⟧/],
    [
      { curveSource: 'aggregate', configVersion: null, configVersionSource: 'mixed' },
      /⟦This set's labels were drafted under several configurations/,
    ],
    [{ curveSource: 'aggregate', configVersion: null }, /⟦Using this set's combined curve; no configuration/],
  ] as const)('takes the curve note %o from the catalog', async (extra, note) => {
    const e = estimate({ ...extra, calibration: { ...estimate().calibration, auroc: null } });
    await open(e);
    await screen.findByText(note);
    // Without an AUROC, the undiscriminating warning has its shorter form.
    expect(screen.getByText(/⟦Confidence ranks correctness no better than chance, so/)).toBeInTheDocument();
  });

  it('takes the nothing to review state from the catalog', async () => {
    await open(estimate({ totalDocs: 0, docsToReview: 0, inspectedDocs: 3, setDocs: 3, wholeSetInspected: true }));
    await screen.findByText('⟦Nothing to review⟧');
    expect(screen.getByRole('button', { name: "⟦Review the set's documents⟧" })).toBeInTheDocument();
    expect(screen.getByText(/⟦ and open a document's Edit.⟧/)).toBeInTheDocument();
    expect(outside(['lending-set'])).toEqual([]);
  });

  it('takes the partial sample states, of a known and an unknown size, from the catalog', async () => {
    await open(estimate({ totalDocs: 0, docsToReview: 0, inspectedDocs: 200, setDocs: 500, wholeSetInspected: false }));
    await screen.findByText('⟦No draft labels in the sample⟧');
    expect(screen.getByText(/⟦The estimate read ⟧200⟦ of ⟧500⟦ documents⟧/)).toBeInTheDocument();
    expect(outside(['lending-set', '200', '500'])).toEqual([]);
  });

  it('takes the sample of unknown size from the catalog', async () => {
    await open(estimate({ totalDocs: 0, docsToReview: 0, inspectedDocs: 200, setDocs: 200, wholeSetInspected: false }));
    await screen.findByText(/⟦The estimate read the first ⟧200/);
    expect(screen.getByText(/⟦ · no draft labels among the first ⟧200/)).toBeInTheDocument();
    expect(outside(['lending-set', '200'])).toEqual([]);
  });

  it('takes both errors and the loading state from the catalog', async () => {
    graphql.mockReturnValue(new Promise(() => {}));
    const { unmount } = renderWithIntl(
      <ReviewEffortModal visible testSetId="lending-set" onDismiss={() => {}} onContinue={() => {}} onReviewDocuments={() => {}} />,
      FR_CA,
    );
    await screen.findByText('⟦Calculating review effort…⟧');
    expect(outside(['lending-set'])).toEqual([]);
    unmount();

    await open(null);
    await screen.findByText('⟦The review estimate could not be calculated for this test set.⟧');
    expect(outside(['lending-set'])).toEqual([]);
  });

  it('takes the request failure from the catalog', async () => {
    graphql.mockRejectedValue(new Error('boom'));
    renderWithIntl(
      <ReviewEffortModal visible testSetId="lending-set" onDismiss={() => {}} onContinue={() => {}} onReviewDocuments={() => {}} />,
      FR_CA,
    );
    await screen.findByText('⟦Failed to calculate the review estimate. Please try again.⟧');
    expect(outside(['lending-set'])).toEqual([]);
  });
});
