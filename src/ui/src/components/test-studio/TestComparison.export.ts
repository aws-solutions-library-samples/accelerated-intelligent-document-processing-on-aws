// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
/**
 * The CSV the Test Studio comparison downloads (Download as CSV). Its section headings, column
 * headers, row names and the words in its cells (N/A, Total, Subtotal) stay English on purpose,
 * in every language of the page, and its numbers keep their locale-neutral form (toFixed, a
 * leading $): the file is read by other tools. The page shows the same figures through messages.
 */
import {
  averageWeightedScoreOf,
  calculateAvgCostPerPage,
  hasFieldMetricEntries,
  parseConfidenceMetrics,
  parseConfigSettingValues,
} from '../../graphql/awsjson-parsers';
import type { CostBreakdown } from '../../graphql/awsjson-types';
import { formatConfigVersionText, type ConfigVersion } from './utils/configVersionUtils';

/** A configuration setting that differs between the compared runs, as the comparison returns it. */
export interface ComparisonConfigRow {
  setting: string;
  values: string | Record<string, string>;
}

/**
 * The comparison CSV of `completeTestRuns` (the runs that completed, keyed by test run id), with
 * the configuration settings that differ between them.
 */
export const comparisonCsv = (
  completeTestRuns: Record<string, Record<string, unknown>>,
  configs: readonly ComparisonConfigRow[] | undefined,
  versions: ConfigVersion[],
): string => {
  // Create headers
  const headers = ['Metric', ...Object.keys(completeTestRuns)];

  // Create rows for performance metrics
  const performanceRows = [
    ['Test Set', ...Object.values(completeTestRuns).map((run) => run.testSetName || 'N/A')],
    ['Context', ...Object.values(completeTestRuns).map((run) => run.context || 'N/A')],
    [
      'Config Profile',
      ...Object.values(completeTestRuns).map((run) =>
        formatConfigVersionText(run.configVersion as string | undefined, versions, run.configRevision as number | undefined),
      ),
    ],
    ['Files Processed', ...Object.values(completeTestRuns).map((run) => run.filesCount ?? 'N/A')],
    ['Files Completed', ...Object.values(completeTestRuns).map((run) => run.completedFiles ?? 'N/A')],
    ['Files Failed', ...Object.values(completeTestRuns).map((run) => run.failedFiles ?? 'N/A')],
    [
      'Total Cost',
      ...Object.values(completeTestRuns).map((run) =>
        run.totalCost !== null && run.totalCost !== undefined ? `$${Number(run.totalCost).toFixed(4)}` : 'N/A',
      ),
    ],
    [
      'Avg Cost/Page',
      ...Object.values(completeTestRuns).map((run) => {
        const avg = calculateAvgCostPerPage(run.totalCost as number, run.costBreakdown as CostBreakdown);
        return avg !== null ? `$${avg.toFixed(4)}` : 'N/A';
      }),
    ],
    [
      'Average Accuracy',
      ...Object.values(completeTestRuns).map((run) =>
        run.overallAccuracy !== null && run.overallAccuracy !== undefined ? Number(run.overallAccuracy).toFixed(3) : 'N/A',
      ),
    ],
    [
      'Average Confidence',
      ...Object.values(completeTestRuns).map((run) =>
        run.averageConfidence !== null && run.averageConfidence !== undefined
          ? `${(Number(run.averageConfidence) * 100).toFixed(1)}%`
          : 'N/A',
      ),
    ],
    [
      'Confidence AUROC',
      ...Object.values(completeTestRuns).map((run) => {
        if (run.confidenceMetrics) {
          const parsed = parseConfidenceMetrics(run.confidenceMetrics);
          const auroc = parsed?.overall?.auroc?.value;
          return auroc !== null && auroc !== undefined ? Number(auroc).toFixed(3) : 'N/A';
        }
        return 'N/A';
      }),
    ],
    [
      'Confidence ECE',
      ...Object.values(completeTestRuns).map((run) => {
        if (run.confidenceMetrics) {
          const parsed = parseConfidenceMetrics(run.confidenceMetrics);
          const ece = parsed?.overall?.ece?.value;
          return ece !== null && ece !== undefined ? Number(ece).toFixed(3) : 'N/A';
        }
        return 'N/A';
      }),
    ],
    [
      'Confidence Brier',
      ...Object.values(completeTestRuns).map((run) => {
        if (run.confidenceMetrics) {
          const parsed = parseConfidenceMetrics(run.confidenceMetrics);
          const brier = parsed?.overall?.brier?.value;
          return brier !== null && brier !== undefined ? Number(brier).toFixed(3) : 'N/A';
        }
        return 'N/A';
      }),
    ],
    [
      'ECARB@30',
      ...Object.values(completeTestRuns).map((run) => {
        if (run.confidenceMetrics) {
          const parsed = parseConfidenceMetrics(run.confidenceMetrics);
          const ecab = (
            parsed?.overall?.error_capture_at_budget as { budgets?: Record<string, { pct_errors_caught?: number; gain?: number }> }
          )?.budgets?.['0.30'];
          if (
            ecab &&
            ecab.pct_errors_caught !== null &&
            ecab.pct_errors_caught !== undefined &&
            ecab.gain !== null &&
            ecab.gain !== undefined
          ) {
            return `${(ecab.pct_errors_caught * 100).toFixed(0)}% (${ecab.gain.toFixed(1)}x)`;
          }
        }
        return 'N/A';
      }),
    ],
    [
      'Confidence Coverage',
      ...Object.values(completeTestRuns).map((run) => {
        if (run.confidenceMetrics) {
          const parsed = parseConfidenceMetrics(run.confidenceMetrics);
          const coverage = parsed?.coverage;
          if (coverage && coverage.ratio !== null && coverage.ratio !== undefined) {
            return `${(coverage.ratio * 100).toFixed(1)}% (${coverage.fields_with_confidence}/${coverage.fields_total})`;
          }
        }
        return 'N/A';
      }),
    ],
    [
      'Average Weighted Overall Score',
      ...Object.values(completeTestRuns).map((run) => {
        // The resolver's mean first, so a run whose per-document scores were not
        // stored still shows it (#2687); see averageWeightedScoreOf.
        const avg = averageWeightedScoreOf(run);
        return avg !== null ? avg.toFixed(3) : 'N/A';
      }),
    ],
    [
      'Duration',
      ...Object.values(completeTestRuns).map((run) => {
        if (run.createdAt && run.completedAt) {
          const duration = new Date(run.completedAt as string).getTime() - new Date(run.createdAt as string).getTime();
          const minutes = Math.floor(duration / 60000);
          const seconds = Math.floor((duration % 60000) / 1000);
          return minutes > 0 ? `${minutes}m ${seconds}s` : `${seconds}s`;
        }
        return 'N/A';
      }),
    ],
  ];

  // Add cost breakdown rows
  const costRows: string[][] = [];
  const allCostItems = new Set<string>();

  Object.values(completeTestRuns).forEach((testRun) => {
    if (testRun.costBreakdown) {
      Object.entries(testRun.costBreakdown as Record<string, Record<string, unknown>>).forEach(([context, services]) => {
        Object.keys(services).forEach((serviceUnit) => {
          // Parse service/api_unit format: find last underscore to separate unit
          const lastUnderscoreIndex = serviceUnit.lastIndexOf('_');
          const serviceApi = serviceUnit.substring(0, lastUnderscoreIndex);
          const unit = serviceUnit.substring(lastUnderscoreIndex + 1);
          const [service, ...apiParts] = serviceApi.split('/');
          const api = apiParts.join('/');
          allCostItems.add(`${context}|${service}/${api}|${unit}`);
        });
      });
    }
  });

  // Add cost breakdown header
  costRows.push(['Context', 'Service/Api', 'Unit', ...Object.keys(completeTestRuns)]);

  const sortedCostItems = Array.from(allCostItems).sort();
  const contexts = [...new Set(sortedCostItems.map((item) => String(item).split('|')[0]))];

  contexts.forEach((context) => {
    const contextItems = sortedCostItems.filter((item) => String(item).startsWith(`${context}|`));

    // Add context items
    contextItems.forEach((itemKey) => {
      const [ctx, serviceApi, unit] = String(itemKey).split('|');
      const row = [ctx, serviceApi, unit];

      Object.entries(completeTestRuns).forEach(([_testRunId, testRun]) => {
        const costBd = testRun.costBreakdown as Record<string, Record<string, Record<string, unknown>>> | undefined;
        const services = costBd?.[ctx] || {};
        const serviceKey = Object.keys(services).find((key) => {
          const lastUnderscoreIndex = key.lastIndexOf('_');
          const keyServiceApi = key.substring(0, lastUnderscoreIndex);
          const keyUnit = key.substring(lastUnderscoreIndex + 1);
          return keyServiceApi === serviceApi && keyUnit === unit;
        });

        const details = (serviceKey ? services[serviceKey] : {}) as Record<string, unknown>;
        const estimatedCost = Number(details.estimated_cost) || 0;
        row.push(estimatedCost > 0 ? `$${estimatedCost.toFixed(4)}` : 'N/A');
      });

      costRows.push(row);
    });

    // Add subtotal row
    const subtotalRow = ['', `${context} Subtotal`, ''];
    Object.keys(completeTestRuns).forEach((testRunId) => {
      const contextTotal = contextItems.reduce((sum, itemKey) => {
        const [ctx, serviceApi, unit] = String(itemKey).split('|');
        const costBd = completeTestRuns[testRunId].costBreakdown as Record<string, Record<string, Record<string, unknown>>> | undefined;
        const services = costBd?.[ctx] || {};
        const serviceKey = Object.keys(services).find((key) => {
          const lastUnderscoreIndex = key.lastIndexOf('_');
          const keyServiceApi = key.substring(0, lastUnderscoreIndex);
          const keyUnit = key.substring(lastUnderscoreIndex + 1);
          return keyServiceApi === serviceApi && keyUnit === unit;
        });
        const details = (serviceKey ? services[serviceKey] : {}) as Record<string, unknown>;
        const estimatedCost = Number(details.estimated_cost) || 0;
        return sum + estimatedCost;
      }, 0);
      subtotalRow.push(`$${Number(contextTotal).toFixed(4)}`);
    });
    costRows.push(subtotalRow);
  });

  // Add total row
  const totalRow = ['', 'Total', ''];
  Object.keys(completeTestRuns).forEach((testRunId) => {
    const grandTotal = sortedCostItems.reduce((sum, itemKey) => {
      const [context, serviceApi, unit] = String(itemKey).split('|');
      const costBd = completeTestRuns[testRunId].costBreakdown as Record<string, Record<string, Record<string, unknown>>> | undefined;
      const services = costBd?.[context] || {};
      const serviceKey = Object.keys(services).find((key) => {
        const lastUnderscoreIndex = key.lastIndexOf('_');
        const keyServiceApi = key.substring(0, lastUnderscoreIndex);
        const keyUnit = key.substring(lastUnderscoreIndex + 1);
        return keyServiceApi === serviceApi && keyUnit === unit;
      });
      const details = (serviceKey ? services[serviceKey] : {}) as Record<string, unknown>;
      const estimatedCost = Number(details.estimated_cost) || 0;
      return sum + estimatedCost;
    }, 0);
    totalRow.push(`$${Number(grandTotal).toFixed(4)}`);
  });
  costRows.push(totalRow);

  // Add usage breakdown rows
  const usageRows: string[][] = [];
  usageRows.push(['Context', 'Service/Api', 'Unit', ...Object.keys(completeTestRuns)]);

  Array.from(allCostItems)
    .sort()
    .forEach((itemKey) => {
      const [context, serviceApi, unit] = String(itemKey).split('|');
      const row = [context, serviceApi, unit];

      Object.entries(completeTestRuns).forEach(([_testRunId, testRun]) => {
        const costBd = testRun.costBreakdown as Record<string, Record<string, Record<string, unknown>>> | undefined;
        const services = costBd?.[context] || {};
        const serviceKey = Object.keys(services).find((key) => {
          const lastUnderscoreIndex = key.lastIndexOf('_');
          const keyServiceApi = key.substring(0, lastUnderscoreIndex);
          const keyUnit = key.substring(lastUnderscoreIndex + 1);
          return keyServiceApi === serviceApi && keyUnit === unit;
        });

        const details = (serviceKey ? services[serviceKey] : {}) as Record<string, unknown>;
        const value = Number(details.value) || 0;
        row.push(value > 0 ? String(value) : 'N/A');
      });

      usageRows.push(row);
    });

  // Add accuracy breakdown rows
  const accuracyRows: string[][] = [];
  const allAccuracyMetrics = new Set<string>();
  Object.values(completeTestRuns).forEach((testRun) => {
    if (testRun.accuracyBreakdown) {
      Object.keys(testRun.accuracyBreakdown as Record<string, unknown>).forEach((metric) => {
        allAccuracyMetrics.add(metric);
      });
    }
  });

  // Add accuracy breakdown header
  accuracyRows.push(['Accuracy Metric', ...Object.keys(completeTestRuns)]);

  // Add accuracy breakdown metrics
  Array.from(allAccuracyMetrics).forEach((metricKey) => {
    const row = [
      String(metricKey)
        .replace(/_/g, ' ')
        .replace(/\b\w/g, (l) => l.toUpperCase()),
    ];
    Object.entries(completeTestRuns).forEach(([_testRunId, testRun]) => {
      const accuracyBreakdown = (testRun.accuracyBreakdown || {}) as Record<string, number>;
      const value = accuracyBreakdown[metricKey as string];
      // Empty, not 0.000, for a metric the run did not score (see metricValue.ts).
      const displayValue = value !== null && value !== undefined ? Number(value).toFixed(3) : '';
      row.push(displayValue);
    });
    accuracyRows.push(row);
  });

  // Add weighted overall score to accuracy breakdown. Excluded docs
  // (no extractable schema) are dropped by ``parseWeightedOverallScoresFinite``.
  const weightedRow = ['Weighted Overall Score'];
  Object.entries(completeTestRuns).forEach(([_testRunId, testRun]) => {
    const avg = averageWeightedScoreOf(testRun);
    weightedRow.push(avg !== null ? avg.toFixed(3) : 'N/A');
  });
  accuracyRows.push(weightedRow);

  // Add config comparison rows
  const configRows: string[][] = [];
  if (configs && configs.length > 0) {
    configs.forEach((config) => {
      const values = parseConfigSettingValues(config.values as string);
      const row = [config.setting, ...Object.keys(completeTestRuns).map((testRunId) => String(values[testRunId] ?? 'N/A'))];
      configRows.push(row);
    });
  }

  // Add field metrics rows (only when same test set)
  const fieldMetricsRows: string[][] = [];
  const testSetNames = new Set(Object.values(completeTestRuns).map((r) => r.testSetName));
  const hasFieldMetrics = Object.values(completeTestRuns).some(hasFieldMetricEntries);

  // Parse confidence metrics for CSV export (outside if block for later reference)
  const confidenceDataMapCsv: Record<string, ReturnType<typeof parseConfidenceMetrics>> = {};
  let hasConfidenceDataCsv = false;

  if (testSetNames.size === 1 && hasFieldMetrics) {
    Object.entries(completeTestRuns).forEach(([testRunId, testRun]) => {
      if (testRun.confidenceMetrics) {
        const parsed = parseConfidenceMetrics(testRun.confidenceMetrics);
        if (parsed) {
          confidenceDataMapCsv[testRunId] = parsed;
        }
      }
    });

    hasConfidenceDataCsv = Object.values(confidenceDataMapCsv).some((data) => data && data.fields && Object.keys(data.fields).length > 0);

    const allFields = new Set<string>();
    Object.values(completeTestRuns).forEach((r) => {
      if (r.fieldMetrics) Object.keys(r.fieldMetrics as Record<string, unknown>).forEach((f) => allFields.add(f));
    });

    // Create header row - merge confidence metrics into same column
    const headerRow = ['Field Name'];
    Object.keys(completeTestRuns).forEach((testRunId) => {
      if (hasConfidenceDataCsv) {
        headerRow.push(`${testRunId} (Acc/Prec/Rec/AUROC/ECE/Brier)`);
      } else {
        headerRow.push(`${testRunId} (Acc/Prec/Rec)`);
      }
    });
    fieldMetricsRows.push(headerRow);

    Array.from(allFields)
      .sort()
      .forEach((fieldName) => {
        const row = [fieldName];
        Object.entries(completeTestRuns).forEach(([testRunId, testRun]) => {
          const fm = testRun.fieldMetrics as Record<string, Record<string, number>> | undefined;
          const m = fm?.[fieldName];
          let cellValue = '';

          if (m) {
            const tp = m.tp ?? 0,
              fp = m.fp ?? 0,
              tn = m.tn ?? 0,
              fn = m.fn ?? 0;
            const total = tp + fp + tn + fn;
            const acc = total > 0 ? ((tp + tn) / total).toFixed(3) : 'N/A';
            const prec = tp + fp > 0 ? (tp / (tp + fp)).toFixed(3) : 'N/A';
            const rec = tp + fn > 0 ? (tp / (tp + fn)).toFixed(3) : 'N/A';
            cellValue = `${acc} / ${prec} / ${rec}`;
          } else {
            cellValue = 'N/A / N/A / N/A';
          }

          // Merge confidence metrics into same column if available
          if (hasConfidenceDataCsv) {
            const confData = confidenceDataMapCsv[testRunId];
            const fieldConf = confData?.fields?.[fieldName];

            const auroc =
              fieldConf?.auroc?.value !== undefined && fieldConf.auroc.value !== null ? fieldConf.auroc.value.toFixed(3) : 'N/A';
            const ece = fieldConf?.ece?.value !== undefined && fieldConf.ece.value !== null ? fieldConf.ece.value.toFixed(3) : 'N/A';
            const brier =
              fieldConf?.brier?.value !== undefined && fieldConf.brier.value !== null ? fieldConf.brier.value.toFixed(3) : 'N/A';

            cellValue = `${cellValue} / ${auroc} / ${ece} / ${brier}`;
          }

          row.push(cellValue);
        });
        fieldMetricsRows.push(row);
      });
  }

  // Combine all data
  const csvData = [
    headers,
    ['=== PERFORMANCE METRICS ==='],
    ...performanceRows,
    [''],
    ['=== CONFIGURATION COMPARISON ==='],
    ...configRows,
    [''],
    ['=== AVERAGE ACCURACY BREAKDOWN ==='],
    ...accuracyRows,
    [''],
    ...(fieldMetricsRows.length > 0
      ? [
          [
            hasConfidenceDataCsv
              ? '=== FIELD LEVEL METRICS (Accuracy / Precision / Recall / AUROC / ECE / Brier / ECARB@30) ==='
              : '=== FIELD LEVEL METRICS (Accuracy / Precision / Recall) ===',
          ],
          ...fieldMetricsRows,
          [''],
        ]
      : []),
    ['=== COST BREAKDOWN ==='],
    ...costRows,
    [''],
    ['=== USAGE BREAKDOWN ==='],
    ...usageRows,
  ];

  return csvData.map((row) => row.map((field: unknown) => `"${String(field).replace(/"/g, '""')}"`).join(',')).join('\n'); // nosemgrep: javascript.lang.security.audit.incomplete-sanitization.incomplete-sanitization - Standard RFC 4180 CSV double-quote escaping
};
