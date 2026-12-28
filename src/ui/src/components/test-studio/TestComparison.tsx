// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useState, useEffect } from 'react';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  Container,
  Header,
  SpaceBetween,
  Table,
  Box,
  Button,
  ButtonDropdown,
  ProgressBar,
  Select,
  CollectionPreferences,
  ExpandableSection,
} from '@cloudscape-design/components';
import { generateClient } from '../../api/client-shim';
import { compareTestRuns } from '../../graphql/generated';
import TestStudioHeader from './TestStudioHeader';
import { ComparisonOmittedDetailNotice } from './OmittedDetailNotice';
import useLocalStorage from '../common/local-storage';
import useUserRole from '../../hooks/use-user-role';
import { CONFIGURATION_ROLES, opensPage } from '../../routes/page-roles';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import { formatConfigVersionLink, formatConfigVersionText, type ConfigVersion as UtilsConfigVersion } from './utils/configVersionUtils';
import MetricInfo, { ACCURACY_METRIC_MAP, SPLIT_METRIC_MAP } from './utils/MetricInfo';
import {
  averageWeightedScoreOf,
  calculateAvgCostPerPage,
  hasFieldMetricEntries,
  parseComparisonMetrics,
  parseConfidenceMetrics,
  parseConfigSettingValues,
  parseWeightedOverallScoresFinite,
} from '../../graphql/awsjson-parsers';
import type { CostBreakdown } from '../../graphql/awsjson-types';
import { useFormatters } from '../../i18n/format';
import { isSplitRateKey, metricText, withMeasuredValues } from './metricValue';
import { colorTextBodySecondary, colorTextLinkDefault } from '@cloudscape-design/design-tokens';

const client = generateClient();

/**
 * The page's text. The CSV export keeps its English headings, so that tools reading
 * the file keep working, and the JSON export has no text of its own.
 */
const messages = defineMessages<{
  title: NoMessageValues;
  titleWithCount: { readonly count: number };
  loading: NoMessageValues;
  noData: NoMessageValues;
  error: { readonly error: string };
  errorFallback: NoMessageValues;
  download: NoMessageValues;
  notAvailable: NoMessageValues;
  durationMinutes: { readonly minutes: number; readonly seconds: number };
  durationSeconds: { readonly seconds: number };
  preferencesTitle: NoMessageValues;
  preferencesConfirm: NoMessageValues;
  preferencesCancel: NoMessageValues;
  wrapLines: NoMessageValues;
  wrapLinesDescription: NoMessageValues;
  performanceHeader: NoMessageValues;
  incompleteRuns: NoMessageValues;
  noCompletedRuns: NoMessageValues;
  columnMetric: NoMessageValues;
  rowTestSet: NoMessageValues;
  rowContext: NoMessageValues;
  rowConfigProfile: NoMessageValues;
  rowFilesProcessed: NoMessageValues;
  rowFilesCompleted: NoMessageValues;
  rowFilesFailed: NoMessageValues;
  rowTotalCost: NoMessageValues;
  rowAvgCostPerPage: NoMessageValues;
  rowAverageAccuracy: NoMessageValues;
  rowAverageWeightedScore: NoMessageValues;
  rowAverageConfidence: NoMessageValues;
  rowDuration: NoMessageValues;
  lowestHeader: NoMessageValues;
  lowestSelectCount: NoMessageValues;
  lowestScore: { readonly score: string };
  lowestEmpty: NoMessageValues;
  configHeader: NoMessageValues;
  configEmpty: NoMessageValues;
  configColumnSetting: NoMessageValues;
  comparatorHeader: NoMessageValues;
  comparatorDescription: NoMessageValues;
  comparatorColumnAttribute: NoMessageValues;
  accuracyHeader: NoMessageValues;
  accuracyEmpty: NoMessageValues;
  additionalMetrics: NoMessageValues;
  rowWeightedOverallScore: { readonly group: MessageTag };
  rowPageLevelAccuracy: { readonly group: MessageTag };
  rowSplitAccuracyWithOrder: { readonly group: MessageTag };
  rowExtractionMetric: { readonly group: MessageTag; readonly name: string };
  rowClassificationMetric: { readonly group: MessageTag; readonly name: string };
  rowAuroc: { readonly group: MessageTag };
  rowEce: { readonly group: MessageTag };
  rowBrier: { readonly group: MessageTag };
  rowEcarb30: { readonly group: MessageTag };
  rowCoverageRatio: { readonly group: MessageTag };
  ecarbValue: { readonly percent: string; readonly gain: string };
  coverageValue: { readonly percent: string; readonly withConfidence: number; readonly total: number };
  fieldHeader: NoMessageValues;
  fieldDescription: NoMessageValues;
  fieldDescriptionWithConfidence: NoMessageValues;
  fieldViewDetails: { readonly count: number };
  fieldColumnName: NoMessageValues;
  costHeader: NoMessageValues;
  costEmpty: NoMessageValues;
  columnContext: NoMessageValues;
  columnServiceApi: NoMessageValues;
  columnUnit: NoMessageValues;
  costSubtotal: { readonly context: string };
  costTotal: NoMessageValues;
  usageHeader: NoMessageValues;
  usageEmpty: NoMessageValues;
}>({
  title: {
    id: 'testStudio.comparison.title',
    defaultMessage: 'Compare Test Runs',
    description: 'Title of the Test Studio page that compares two or more test runs side by side, while it loads or when it shows nothing.',
  },
  titleWithCount: {
    id: 'testStudio.comparison.titleWithCount',
    defaultMessage: 'Compare Test Runs ({count, number})',
    description: 'Title of the Test Studio page that compares test runs. {count} is how many completed test runs the page compares.',
  },
  loading: {
    id: 'testStudio.comparison.loading',
    defaultMessage: 'Loading comparison...',
    description: 'Label of the progress bar shown while the comparison of the selected test runs is being computed.',
  },
  noData: {
    id: 'testStudio.comparison.noData',
    defaultMessage: 'No comparison data available',
    description: 'Shown on the page comparing test runs when there is nothing to compare, for example fewer than two runs were selected.',
  },
  error: {
    id: 'testStudio.comparison.error',
    defaultMessage: 'Error: {error}',
    description: 'Shown on the page comparing test runs when the comparison failed. {error} is the text the server sent, shown as it is.',
  },
  errorFallback: {
    id: 'testStudio.comparison.errorFallback',
    defaultMessage: 'Error comparing test runs',
    description: 'Error text on the page comparing test runs when the failure came with no text of its own.',
  },
  download: {
    id: 'testStudio.comparison.download',
    defaultMessage: 'Download the comparison',
    description: 'Accessible label of the download menu on the page comparing test runs; its items are the file formats CSV and JSON.',
  },
  notAvailable: {
    id: 'testStudio.comparison.notAvailable',
    defaultMessage: 'N/A',
    description: 'Value in a table cell of the page comparing test runs when that run has no value for the row (not available).',
  },
  durationMinutes: {
    id: 'testStudio.comparison.durationMinutes',
    defaultMessage: '{minutes}m {seconds}s',
    description: 'How long a test run took, in the Duration row of the page comparing test runs: minutes and seconds.',
  },
  durationSeconds: {
    id: 'testStudio.comparison.durationSeconds',
    defaultMessage: '{seconds}s',
    description: 'How long a test run took, in the Duration row of the page comparing test runs, when it took less than a minute.',
  },
  preferencesTitle: {
    id: 'testStudio.comparison.preferences.title',
    defaultMessage: 'Preferences',
    description: 'Title of the preferences dialog of the tables on the page comparing test runs.',
  },
  preferencesConfirm: {
    id: 'testStudio.comparison.preferences.confirm',
    defaultMessage: 'Confirm',
    description: 'Button of the preferences dialog on the page comparing test runs that applies the choices.',
  },
  preferencesCancel: {
    id: 'testStudio.comparison.preferences.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the preferences dialog on the page comparing test runs that closes it without applying the choices.',
  },
  wrapLines: {
    id: 'testStudio.comparison.preferences.wrapLines',
    defaultMessage: 'Wrap lines',
    description: 'Checkbox in the preferences dialog on the page comparing test runs.',
  },
  wrapLinesDescription: {
    id: 'testStudio.comparison.preferences.wrapLinesDescription',
    defaultMessage: 'Check to see all the text and wrap the lines',
    description: 'Help text of the Wrap lines checkbox in the preferences dialog on the page comparing test runs.',
  },
  performanceHeader: {
    id: 'testStudio.comparison.performance.header',
    defaultMessage: 'Performance Metrics',
    description: 'Heading of the first table on the page comparing test runs: one row per metric, one column per run.',
  },
  incompleteRuns: {
    id: 'testStudio.comparison.performance.incompleteRuns',
    defaultMessage: 'Some test runs are not complete. Only showing results for completed test runs.',
    description: 'Warning under the Performance Metrics heading when some of the selected test runs have not finished.',
  },
  noCompletedRuns: {
    id: 'testStudio.comparison.performance.empty',
    defaultMessage: 'No completed test runs available',
    description: 'Shown in place of the Performance Metrics table when none of the selected test runs has finished.',
  },
  columnMetric: {
    id: 'testStudio.comparison.column.metric',
    defaultMessage: 'Metric',
    description: 'Header of the first column of the metric tables on the page comparing test runs; the other columns are the runs.',
  },
  rowTestSet: {
    id: 'testStudio.comparison.row.testSet',
    defaultMessage: 'Test Set',
    description: 'Row of the Performance Metrics table on the page comparing test runs: the test set each run used.',
  },
  rowContext: {
    id: 'testStudio.comparison.row.context',
    defaultMessage: 'Context',
    description: 'Row of the Performance Metrics table on the page comparing test runs: the context text given when each run was started.',
  },
  rowConfigProfile: {
    id: 'testStudio.comparison.row.configProfile',
    defaultMessage: 'Config Profile',
    description: 'Row of the Performance Metrics table on the page comparing test runs: the configuration profile each run used.',
  },
  rowFilesProcessed: {
    id: 'testStudio.comparison.row.filesProcessed',
    defaultMessage: 'Files Processed',
    description: 'Row of the Performance Metrics table on the page comparing test runs: how many files each run processed.',
  },
  rowFilesCompleted: {
    id: 'testStudio.comparison.row.filesCompleted',
    defaultMessage: 'Files Completed',
    description: 'Row of the Performance Metrics table on the page comparing test runs: how many files each run completed.',
  },
  rowFilesFailed: {
    id: 'testStudio.comparison.row.filesFailed',
    defaultMessage: 'Files Failed',
    description: 'Row of the Performance Metrics table on the page comparing test runs: how many files failed in each run.',
  },
  rowTotalCost: {
    id: 'testStudio.comparison.row.totalCost',
    defaultMessage: 'Total Cost',
    description: 'Row of the Performance Metrics table on the page comparing test runs: the estimated cost of each run.',
  },
  rowAvgCostPerPage: {
    id: 'testStudio.comparison.row.avgCostPerPage',
    defaultMessage: 'Avg Cost/Page',
    description: 'Row of the Performance Metrics table on the page comparing test runs: the average estimated cost per page.',
  },
  rowAverageAccuracy: {
    id: 'testStudio.comparison.row.averageAccuracy',
    defaultMessage: 'Average Accuracy',
    description: 'Row of the Performance Metrics table on the page comparing test runs, followed by an information icon.',
  },
  rowAverageWeightedScore: {
    id: 'testStudio.comparison.row.averageWeightedScore',
    defaultMessage: 'Average Weighted Overall Score',
    description: 'Row of the Performance Metrics table on the page comparing test runs, followed by an information icon.',
  },
  rowAverageConfidence: {
    id: 'testStudio.comparison.row.averageConfidence',
    defaultMessage: 'Average Confidence',
    description: 'Row of the Performance Metrics table on the page comparing test runs, followed by an information icon.',
  },
  rowDuration: {
    id: 'testStudio.comparison.row.duration',
    defaultMessage: 'Duration',
    description: 'Row of the Performance Metrics table on the page comparing test runs: how long each run took.',
  },
  lowestHeader: {
    id: 'testStudio.comparison.lowest.header',
    defaultMessage: 'Documents with Lowest Weighted Overall Scores Across Tests',
    description: 'Heading of the table on the page comparing test runs that lists, per run, its documents with the lowest scores.',
  },
  lowestSelectCount: {
    id: 'testStudio.comparison.lowest.selectCount',
    defaultMessage: 'Select count',
    description: 'Placeholder of the selector that chooses how many lowest-scoring documents to list per run.',
  },
  lowestScore: {
    id: 'testStudio.comparison.lowest.score',
    defaultMessage: 'Score: {score}',
    description: 'Under a document name in the lowest-scores table of the page comparing test runs. {score} is its weighted overall score.',
  },
  lowestEmpty: {
    id: 'testStudio.comparison.lowest.empty',
    defaultMessage: 'No documents with weighted overall scores found',
    description: 'Shown in place of the lowest-scores table when no compared run has a scored document.',
  },
  configHeader: {
    id: 'testStudio.comparison.config.header',
    defaultMessage: 'Configuration Comparison',
    description: 'Heading of the table on the page comparing test runs that lists the configuration settings that differ between the runs.',
  },
  configEmpty: {
    id: 'testStudio.comparison.config.empty',
    defaultMessage: 'No configuration differences found - all test runs use identical configurations',
    description: 'Shown in place of the Configuration Comparison table when every compared run used the same configuration.',
  },
  configColumnSetting: {
    id: 'testStudio.comparison.config.column.setting',
    defaultMessage: 'Config',
    description: 'Header of the first column of the Configuration Comparison table: the name of a configuration setting.',
  },
  comparatorHeader: {
    id: 'testStudio.comparison.comparator.header',
    defaultMessage: 'Comparator Changes',
    description: 'Heading of the table on the page comparing test runs that lists the attributes evaluated differently between runs.',
  },
  comparatorDescription: {
    id: 'testStudio.comparison.comparator.description',
    defaultMessage:
      "Attributes whose applied comparator, threshold or provenance differs between runs. Source: 'configured' means the operator's x-aws-idp-evaluation-method won; 'auto-inferred' means Stickler picked from the field type and name-token.",
    description:
      "Description under the Comparator Changes heading. 'configured' and 'auto-inferred' are the values the table shows in parentheses, kept as written; x-aws-idp-evaluation-method is a schema keyword and Stickler a product name, kept as written.",
  },
  comparatorColumnAttribute: {
    id: 'testStudio.comparison.comparator.column.attribute',
    defaultMessage: 'Attribute',
    description: 'Header of the first column of the Comparator Changes table: the name of a document attribute.',
  },
  accuracyHeader: {
    id: 'testStudio.comparison.accuracy.header',
    defaultMessage: 'Average Accuracy and Split Metrics Comparison',
    description: 'Heading of the table on the page comparing test runs that compares the accuracy and document-split metrics.',
  },
  accuracyEmpty: {
    id: 'testStudio.comparison.accuracy.empty',
    defaultMessage: 'No accuracy or split metrics data available',
    description: 'Shown in place of the accuracy table when no compared run has accuracy or split metrics.',
  },
  additionalMetrics: {
    id: 'testStudio.comparison.accuracy.additionalMetrics',
    defaultMessage: 'Additional Metrics',
    description: 'Header of the expandable section under the accuracy table of the page comparing test runs.',
  },
  rowWeightedOverallScore: {
    id: 'testStudio.comparison.row.weightedOverallScore',
    defaultMessage: '<group>Extraction:</group> Weighted Overall Score',
    description: 'Row of the accuracy table on the page comparing test runs. <group> marks the metric group, shown in grey.',
  },
  rowPageLevelAccuracy: {
    id: 'testStudio.comparison.row.pageLevelAccuracy',
    defaultMessage: '<group>Classification:</group> Page Level Accuracy',
    description: 'Row of the accuracy table on the page comparing test runs. <group> marks the metric group, shown in grey.',
  },
  rowSplitAccuracyWithOrder: {
    id: 'testStudio.comparison.row.splitAccuracyWithOrder',
    defaultMessage: '<group>Classification:</group> Split Accuracy With Order',
    description: 'Row of the accuracy table on the page comparing test runs. <group> marks the metric group, shown in grey.',
  },
  rowExtractionMetric: {
    id: 'testStudio.comparison.row.extractionMetric',
    defaultMessage: '<group>Extraction:</group> {name}',
    description:
      'Row of the Additional Metrics table on the page comparing test runs. <group> marks the metric group, shown in grey; {name} is the metric name the server sends, such as Precision, shown as it is.',
  },
  rowClassificationMetric: {
    id: 'testStudio.comparison.row.classificationMetric',
    defaultMessage: '<group>Classification:</group> {name}',
    description:
      'Row of the Additional Metrics table on the page comparing test runs. <group> marks the metric group, shown in grey; {name} is the metric name the server sends, such as Total Pages, shown as it is.',
  },
  rowAuroc: {
    id: 'testStudio.comparison.row.auroc',
    defaultMessage: '<group>Confidence:</group> AUROC',
    description:
      'Row of the Additional Metrics table on the page comparing test runs. <group> marks the metric group; AUROC is kept as written.',
  },
  rowEce: {
    id: 'testStudio.comparison.row.ece',
    defaultMessage: '<group>Confidence:</group> ECE',
    description:
      'Row of the Additional Metrics table on the page comparing test runs. <group> marks the metric group; ECE is kept as written.',
  },
  rowBrier: {
    id: 'testStudio.comparison.row.brier',
    defaultMessage: '<group>Confidence:</group> Brier Score',
    description: 'Row of the Additional Metrics table on the page comparing test runs. <group> marks the metric group, shown in grey.',
  },
  rowEcarb30: {
    id: 'testStudio.comparison.row.ecarb30',
    defaultMessage: '<group>Confidence:</group> ECARB@30',
    description:
      'Row of the Additional Metrics table on the page comparing test runs. <group> marks the metric group; ECARB@30 is kept as written.',
  },
  rowCoverageRatio: {
    id: 'testStudio.comparison.row.coverageRatio',
    defaultMessage: '<group>Confidence:</group> Coverage Ratio',
    description: 'Row of the Additional Metrics table on the page comparing test runs. <group> marks the metric group, shown in grey.',
  },
  ecarbValue: {
    id: 'testStudio.comparison.ecarbValue',
    defaultMessage: '{percent} ({gain}x)',
    description:
      'Value of the ECARB@30 row on the page comparing test runs. {percent} is the share of errors caught, already formatted; {gain} is how many times better than random review, already formatted.',
  },
  coverageValue: {
    id: 'testStudio.comparison.coverageValue',
    defaultMessage: '{percent} ({withConfidence}/{total})',
    description:
      'Value of the Coverage Ratio row on the page comparing test runs. {percent} is the share of fields with a confidence score, already formatted; {withConfidence} of {total} fields have one.',
  },
  fieldHeader: {
    id: 'testStudio.comparison.fieldMetrics.header',
    defaultMessage: 'Field Level Metrics Comparison',
    description:
      'Heading of the table on the page comparing test runs that compares each field, shown when the runs used the same test set.',
  },
  fieldDescription: {
    id: 'testStudio.comparison.fieldMetrics.description',
    defaultMessage: 'Values shown as: Accuracy / Precision / Recall. Color grading based on accuracy.',
    description: 'Description under the Field Level Metrics Comparison heading: the order of the values in each cell.',
  },
  fieldDescriptionWithConfidence: {
    id: 'testStudio.comparison.fieldMetrics.descriptionWithConfidence',
    defaultMessage: 'Values shown as: Accuracy / Precision / Recall / AUROC / ECE / Brier / ECARB@30. Color grading based on accuracy.',
    description:
      'Description under the Field Level Metrics Comparison heading when the runs have confidence metrics: the order of the values in each cell. AUROC, ECE, Brier and ECARB@30 are kept as written.',
  },
  fieldViewDetails: {
    id: 'testStudio.comparison.fieldMetrics.viewDetails',
    defaultMessage: '{count, plural, one {View Details (# field)} other {View Details (# fields)}}',
    description:
      'Header of the expandable section holding the field table on the page comparing test runs. {count} is how many fields it lists.',
  },
  fieldColumnName: {
    id: 'testStudio.comparison.fieldMetrics.column.fieldName',
    defaultMessage: 'Field Name',
    description: 'Header of the first column of the field table on the page comparing test runs.',
  },
  costHeader: {
    id: 'testStudio.comparison.cost.header',
    defaultMessage: 'Cost Breakdown Comparison',
    description: 'Heading of the table on the page comparing test runs that compares the estimated cost per service and unit.',
  },
  costEmpty: {
    id: 'testStudio.comparison.cost.empty',
    defaultMessage: 'No cost breakdown data available',
    description: 'Shown in place of the cost table when no compared run has a cost breakdown.',
  },
  columnContext: {
    id: 'testStudio.comparison.column.context',
    defaultMessage: 'Context',
    description: 'Header of a column of the cost and usage tables on the page comparing test runs: the processing step, such as OCR.',
  },
  columnServiceApi: {
    id: 'testStudio.comparison.column.serviceApi',
    defaultMessage: 'Service/Api',
    description: 'Header of a column of the cost and usage tables on the page comparing test runs: the AWS service and API called.',
  },
  columnUnit: {
    id: 'testStudio.comparison.column.unit',
    defaultMessage: 'Unit',
    description:
      'Header of a column of the cost and usage tables on the page comparing test runs: the unit measured, such as pages or tokens.',
  },
  costSubtotal: {
    id: 'testStudio.comparison.cost.subtotal',
    defaultMessage: '{context} Subtotal',
    description:
      'Subtotal row of the cost table on the page comparing test runs. {context} is the processing step, such as OCR, shown as it is.',
  },
  costTotal: {
    id: 'testStudio.comparison.cost.total',
    defaultMessage: 'Total',
    description: 'Last row of the cost table on the page comparing test runs: the total cost of each run.',
  },
  usageHeader: {
    id: 'testStudio.comparison.usage.header',
    defaultMessage: 'Usage Breakdown Comparison',
    description: 'Heading of the table on the page comparing test runs that compares how much of each service and unit the runs used.',
  },
  usageEmpty: {
    id: 'testStudio.comparison.usage.empty',
    defaultMessage: 'No usage breakdown data available',
    description: 'Shown in place of the usage table when no compared run has usage data.',
  },
});

/** The metric group in a row label, in grey before the metric's name. */
const metricGroup = (chunks: React.ReactNode[]): React.JSX.Element => <span style={{ color: colorTextBodySecondary }}>{chunks}</span>;

interface TestComparisonProps {
  preSelectedTestRunIds?: string[];
}

interface ComparisonData {
  metrics?: Record<string, Record<string, unknown>>;
  configs?: Array<{ setting: string; values: string | Record<string, string> }>;
  error?: string;
}

/**
 * One row of the cost breakdown comparison. Each test run's cell holds the display
 * string under `testRunId`, and the number it was formatted from under
 * `${testRunId}__cost`, so subtotals and totals add numbers instead of parsing the
 * display string back (which carries the locale's own digits and symbol).
 */
interface CostComparisonRow {
  context: string;
  serviceApi: string;
  unit: string;
  isSubtotal?: boolean;
  isTotal?: boolean;
  [testRunId: string]: string | number | boolean | undefined;
}

/** A run's total cost as a number, or null when the run reports none. */
const totalCostOf = (testRun: Record<string, unknown>): number | null => {
  const n = Number(testRun.totalCost);
  return testRun.totalCost !== null && testRun.totalCost !== undefined && Number.isFinite(n) ? n : null;
};

const TestComparison = ({ preSelectedTestRunIds = [] }: TestComparisonProps): React.JSX.Element => {
  const { versions } = useConfigurationVersions();
  // A user who does not open the Configuration page gets profile names as text, not links to the access notice.
  const { groups } = useUserRole();
  const linkConfiguration = opensPage(CONFIGURATION_ROLES, groups);
  const { formatFixed, formatNumber, formatPercent, formatUsDollars } = useFormatters();
  const intl = useIntl();
  const fixed3 = (value: number): string => formatFixed(value, 3);
  const na = intl.formatMessage(messages.notAvailable);
  /** How long a run took, from its start and end, or N/A. */
  const durationOf = (testRun: Record<string, unknown>): string => {
    if (!testRun.createdAt || !testRun.completedAt) return na;
    const duration = new Date(testRun.completedAt as string).getTime() - new Date(testRun.createdAt as string).getTime();
    const minutes = Math.floor(duration / 60000);
    const seconds = Math.floor((duration % 60000) / 1000);
    return minutes > 0
      ? intl.formatMessage(messages.durationMinutes, { minutes, seconds })
      : intl.formatMessage(messages.durationSeconds, { seconds });
  };
  const [comparisonData, setComparisonData] = useState<ComparisonData | null>(null);
  const [comparing, setComparing] = useState(false);
  const [currentAttempt, setCurrentAttempt] = useState(1);
  const [lowestScoreCount, setLowestScoreCount] = useState<Record<string, unknown>>({ label: '5', value: 5 });
  const [preferences, setPreferences] = useLocalStorage('test-comparison-preferences', { wrapLines: false });

  // Color grading functions
  const getCostColorGrade = (cost: number | null, allCosts: (number | null)[]): React.CSSProperties => {
    if (cost === null) return {};
    const validCosts = allCosts.filter((c): c is number => c !== null);
    if (validCosts.length === 0) return {};

    const sortedCosts = [...validCosts].sort((a, b) => a - b);
    const index = sortedCosts.indexOf(cost);
    const ratio = validCosts.length === 1 ? 0 : index / (validCosts.length - 1);

    // Green → Yellow → Red gradient
    let r, g, b;
    if (ratio <= 0.5) {
      // Green to Yellow (first half)
      const t = ratio * 2;
      r = Math.round(34 + t * (255 - 34)); // 34 to 255
      g = Math.round(139 + t * (255 - 139)); // 139 to 255
      b = Math.round(34 + t * (0 - 34)); // 34 to 0
    } else {
      // Yellow to Red (second half)
      const t = (ratio - 0.5) * 2;
      r = 255; // Stay at 255
      g = Math.round(255 + t * (0 - 255)); // 255 to 0
      b = 0; // Stay at 0
    }

    // Use black text for light backgrounds (yellow range)
    const textColor = ratio > 0.3 && ratio < 0.7 ? 'black' : 'white';

    return { backgroundColor: `rgb(${r}, ${g}, ${b})`, color: textColor };
  };

  // Grades by parsing the rendered cell, so the cells it reads (Average Weighted Overall Score and
  // the accuracy segment of the field-level string) stay `toFixed`; give it numbers before localizing them.
  // A cell that holds no number (N/A, in whichever language) is not graded.
  const getScoreColorGrade = (score: unknown, allScores: unknown[]): React.CSSProperties => {
    const asScore = (s: unknown): number => (typeof s === 'string' ? parseFloat(s) : typeof s === 'number' ? s : NaN);
    const numScore = asScore(score);
    if (!Number.isFinite(numScore)) return {};
    const validScores = allScores.map(asScore).filter((s) => Number.isFinite(s));
    if (validScores.length === 0) return {};

    const sortedScores = [...validScores].sort((a, b) => Number(b) - Number(a)); // Highest to lowest
    const index = sortedScores.indexOf(numScore);
    const ratio = validScores.length === 1 ? 0 : index / (validScores.length - 1);

    // Green → Yellow → Red gradient
    let r, g, b;
    if (ratio <= 0.5) {
      // Green to Yellow (first half)
      const t = ratio * 2;
      r = Math.round(34 + t * (255 - 34)); // 34 to 255
      g = Math.round(139 + t * (255 - 139)); // 139 to 255
      b = Math.round(34 + t * (0 - 34)); // 34 to 0
    } else {
      // Yellow to Red (second half)
      const t = (ratio - 0.5) * 2;
      r = 255; // Stay at 255
      g = Math.round(255 + t * (0 - 255)); // 255 to 0
      b = 0; // Stay at 0
    }

    // Use black text for light backgrounds (yellow range)
    const textColor = ratio > 0.3 && ratio < 0.7 ? 'black' : 'white';

    return { backgroundColor: `rgb(${r}, ${g}, ${b})`, color: textColor };
  };

  const TestComparisonPreferences = ({
    preferences: prefs,
    setPreferences: setPrefs,
  }: {
    preferences: { wrapLines: boolean };
    setPreferences: (prefs: { wrapLines: boolean }) => void;
  }): React.JSX.Element => (
    <CollectionPreferences
      title={intl.formatMessage(messages.preferencesTitle)}
      confirmLabel={intl.formatMessage(messages.preferencesConfirm)}
      cancelLabel={intl.formatMessage(messages.preferencesCancel)}
      preferences={prefs}
      onConfirm={({ detail }) => setPrefs(detail as { wrapLines: boolean })}
      wrapLinesPreference={{
        label: intl.formatMessage(messages.wrapLines),
        description: intl.formatMessage(messages.wrapLinesDescription),
      }}
    />
  );

  useEffect(() => {
    const fetchComparison = async () => {
      if (preSelectedTestRunIds.length >= 2) {
        setComparing(true);
        console.log('=== STARTING COMPARISON ===');
        console.log('Selected test run IDs:', preSelectedTestRunIds);

        try {
          console.log('Making GraphQL request...');
          let result;
          let attempt = 1;
          const maxRetries = 5;

          while (attempt <= maxRetries) {
            try {
              setCurrentAttempt(attempt);
              result = await client.graphql({
                query: compareTestRuns,
                variables: { testRunIds: preSelectedTestRunIds },
              });
              setCurrentAttempt(5); // Set to 100% before completing
              await new Promise((resolve) => setTimeout(resolve, 500)); // Brief pause to show 100%
              break;
            } catch (error) {
              const err = error as { message?: string; code?: string; name?: string; errors?: { errorType?: string; message?: string }[] };
              const isTimeout =
                err.message?.toLowerCase().includes('timeout') ||
                err.code === 'TIMEOUT' ||
                err.message?.includes('Request failed with status code 504') ||
                err.name === 'TimeoutError' ||
                err.code === 'NetworkError' ||
                err.errors?.some(
                  (e: { errorType?: string; message?: string }) =>
                    e.errorType === 'Lambda:ExecutionTimeoutException' || e.message?.toLowerCase().includes('timeout'),
                );
              if (isTimeout && attempt < maxRetries) {
                console.log(`compareTestRuns attempt ${attempt} failed, retrying...`, err.message);
                attempt++;

                // Animate progress during 5-second wait
                const waitTime = 5000;
                const intervalTime = 100;
                const steps = waitTime / intervalTime;
                const startProgress = (attempt - 1) * 20;
                const endProgress = attempt * 20;
                const progressStep = (endProgress - startProgress) / steps;

                let currentProgress = startProgress;
                const progressInterval = setInterval(() => {
                  currentProgress += progressStep;
                  setCurrentAttempt(Math.min(currentProgress / 20, 5));
                }, intervalTime);

                await new Promise((resolve) =>
                  setTimeout(() => {
                    clearInterval(progressInterval);
                    setCurrentAttempt(attempt);
                    resolve(undefined as unknown as void);
                  }, waitTime),
                );

                continue;
              }
              throw error;
            }
          }

          const compareData = result?.data.compareTestRuns;

          // Parse metrics if it's a JSON string
          const parsedData: ComparisonData = {
            configs: (compareData?.configs ?? undefined) as ComparisonData['configs'],
            metrics:
              typeof compareData?.metrics === 'string'
                ? (parseComparisonMetrics(compareData.metrics) as Record<string, Record<string, unknown>>)
                : (compareData?.metrics as Record<string, Record<string, unknown>> | undefined),
          };

          setComparisonData(parsedData);
        } catch (error) {
          console.error('Error comparing test runs:', error);
          const typedError = error as { errors?: Array<{ message: string }>; message?: string };
          const errorMessage =
            typedError.errors?.length && typedError.errors.length > 0
              ? typedError.errors.map((e: { message: string }) => e.message).join('; ')
              : typedError.message || '';
          // An empty error shows the page's own fallback text, in the UI's language.
          setComparisonData({ error: errorMessage });
        } finally {
          setComparing(false);
        }
      }
    };

    fetchComparison();
  }, [preSelectedTestRunIds]);

  // Helper function to create clickable test run ID headers
  const createTestRunHeader = (testRunId: string, truncate = false): React.JSX.Element => {
    const displayId = testRunId;
    const _testSetName = truncate ? completeTestRuns[testRunId]?.testSetName : null;

    if (truncate) {
      return (
        <span
          title={testRunId}
          style={{ cursor: 'pointer', color: colorTextLinkDefault }}
          role="button"
          tabIndex={0}
          onClick={() => {
            window.location.hash = `#/test-studio?tab=results&testRunId=${testRunId}`;
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter' || e.key === ' ') {
              window.location.hash = `#/test-studio?tab=results&testRunId=${testRunId}`;
            }
          }}
        >
          {displayId}
        </span>
      );
    }

    return (
      <Button
        variant="link"
        onClick={() => {
          window.location.hash = `#/test-studio?tab=results&testRunId=${testRunId}`;
        }}
        {...({ title: testRunId } as Record<string, unknown>)}
      >
        {displayId}
      </Button>
    );
  };

  const downloadToCsv = () => {
    if (!comparisonData || !comparisonData.metrics) return;

    // Filter out ``_``-prefixed sentinel keys (server plants ``_comparator_diff``
    // in the metrics payload) BEFORE the status check. Relying on the status
    // check alone worked incidentally (arrays don't have ``.status``) but
    // diverged from ``hasIncompleteRuns`` above which filters by key —
    // making a future refactor that adds a ``.status`` to any sentinel array
    // silently break the CSV export. See the assertion in the server's
    // ``compare_test_runs`` that enforces this key namespace convention.
    const completeTestRuns: Record<string, Record<string, unknown>> = Object.fromEntries(
      Object.entries(comparisonData.metrics)
        .filter(([key]) => !key.startsWith('_'))
        .filter(([, testRun]) => testRun.status === 'COMPLETE' || testRun.status === 'PARTIAL_COMPLETE'),
    );

    // Create headers
    const headers = ['Metric', ...Object.keys(completeTestRuns)];

    // Create rows for performance metrics
    const performanceRows = [
      ['Test Set', ...Object.values(completeTestRuns).map((run) => run.testSetName || 'N/A')],
      ['Context', ...Object.values(completeTestRuns).map((run) => run.context || 'N/A')],
      [
        'Config Profile',
        ...Object.values(completeTestRuns).map((run) =>
          formatConfigVersionText(
            run.configVersion as string | undefined,
            versions as unknown as UtilsConfigVersion[],
            run.configRevision as number | undefined,
          ),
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
        <>
          Average Accuracy
          <MetricInfo metric="Avg Accuracy" />
        </>,
        ...Object.values(completeTestRuns).map((run) =>
          run.overallAccuracy !== null && run.overallAccuracy !== undefined ? Number(run.overallAccuracy).toFixed(3) : 'N/A',
        ),
      ],
      [
        <>
          Average Confidence
          <MetricInfo metric="Avg Confidence" />
        </>,
        ...Object.values(completeTestRuns).map((run) =>
          run.averageConfidence !== null && run.averageConfidence !== undefined
            ? `${(Number(run.averageConfidence) * 100).toFixed(1)}%`
            : 'N/A',
        ),
      ],
      [
        <>
          Confidence AUROC
          <MetricInfo metric="AUROC" />
        </>,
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
        <>
          Confidence ECE
          <MetricInfo metric="ECE" />
        </>,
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
        <>
          Confidence Brier
          <MetricInfo metric="Brier" />
        </>,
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
        <>
          ECARB@30
          <MetricInfo metric="ECARB@30" />
        </>,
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
        <>
          Average Weighted Overall Score
          <MetricInfo metric="Avg Weighted Score" />
        </>,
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
    if (comparisonData.configs && comparisonData.configs.length > 0) {
      comparisonData.configs.forEach((config) => {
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

    // Helper function to extract text from JSX or string for CSV
    const extractTextForCsv = (field: unknown): string => {
      if (React.isValidElement(field)) {
        // Extract text content from JSX fragments
        const extractText = (node: React.ReactNode): string => {
          if (typeof node === 'string' || typeof node === 'number') {
            return String(node);
          }
          if (React.isValidElement(node)) {
            const props = node.props as { children?: React.ReactNode };
            if (props.children) {
              return extractText(props.children);
            }
          }
          if (Array.isArray(node)) {
            return node.map(extractText).join('');
          }
          return '';
        };
        return extractText(field);
      }
      return String(field);
    };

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

    const csvContent = csvData
      .map((row) => row.map((field: unknown) => `"${extractTextForCsv(field).replace(/"/g, '""')}"`).join(','))
      .join('\n'); // nosemgrep: javascript.lang.security.audit.incomplete-sanitization.incomplete-sanitization - Standard RFC 4180 CSV double-quote escaping

    const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    const link = document.createElement('a');
    const url = URL.createObjectURL(blob);
    const now = new Date();
    const timestamp = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(
      2,
      '0',
    )}-${String(now.getHours()).padStart(2, '0')}-${String(now.getMinutes()).padStart(2, '0')}-${String(now.getSeconds()).padStart(
      2,
      '0',
    )}`;
    link.setAttribute('href', url);
    link.setAttribute('download', `test-comparison-${timestamp}.csv`);
    link.style.visibility = 'hidden';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  const downloadToJson = () => {
    if (!comparisonData?.metrics) return;

    // Same ``_``-prefix guard as ``downloadToCsv`` — parity is load-bearing:
    // both consumers walk ``comparisonData.metrics`` and both must filter
    // sentinel keys (``_comparator_diff``) before the status check. See the
    // longer comment in ``downloadToCsv``.
    const completeTestRuns: Record<string, Record<string, unknown>> = Object.fromEntries(
      Object.entries(comparisonData.metrics)
        .filter(([key]) => !key.startsWith('_'))
        .filter(([, testRun]) => testRun.status === 'COMPLETE' || testRun.status === 'PARTIAL_COMPLETE'),
    );

    // Create JSON structure matching the UI sections
    const filteredData = {
      testRuns: Object.keys(completeTestRuns),
      performanceMetrics: Object.fromEntries(
        Object.entries(completeTestRuns).map(([testRunId, testRun]) => [
          testRunId,
          {
            testSetName: testRun.testSetName,
            context: testRun.context,
            configVersion: formatConfigVersionText(
              testRun.configVersion as string | undefined,
              versions,
              testRun.configRevision as number | undefined,
            ),
            filesCount: testRun.filesCount,
            completedFiles: testRun.completedFiles,
            failedFiles: testRun.failedFiles,
            totalCost: testRun.totalCost,
            avgCostPerPage: calculateAvgCostPerPage(testRun.totalCost as number, testRun.costBreakdown as CostBreakdown),
            averageAccuracy: testRun.overallAccuracy,
            averageConfidence: testRun.averageConfidence,
            averageWeightedOverallScore: averageWeightedScoreOf(testRun),
            duration:
              testRun.createdAt && testRun.completedAt
                ? (() => {
                    const duration = new Date(testRun.completedAt as string).getTime() - new Date(testRun.createdAt as string).getTime();
                    const minutes = Math.floor(duration / 60000);
                    const seconds = Math.floor((duration % 60000) / 1000);
                    return minutes > 0 ? `${minutes}m ${seconds}s` : `${seconds}s`;
                  })()
                : 'N/A',
            // Add overall confidence metrics to performance section
            confidenceAuroc: (() => {
              if (testRun.confidenceMetrics) {
                const parsed = parseConfidenceMetrics(testRun.confidenceMetrics);
                return parsed?.overall?.auroc?.value ?? null;
              }
              return null;
            })(),
            confidenceEce: (() => {
              if (testRun.confidenceMetrics) {
                const parsed = parseConfidenceMetrics(testRun.confidenceMetrics);
                return parsed?.overall?.ece?.value ?? null;
              }
              return null;
            })(),
            confidenceBrier: (() => {
              if (testRun.confidenceMetrics) {
                const parsed = parseConfidenceMetrics(testRun.confidenceMetrics);
                return parsed?.overall?.brier?.value ?? null;
              }
              return null;
            })(),
            ecarb30: (() => {
              if (testRun.confidenceMetrics) {
                const parsed = parseConfidenceMetrics(testRun.confidenceMetrics);
                const ecab = (
                  parsed?.overall?.error_capture_at_budget as { budgets?: Record<string, { pct_errors_caught?: number; gain?: number }> }
                )?.budgets?.['0.30'];
                if (
                  ecab?.pct_errors_caught !== null &&
                  ecab?.pct_errors_caught !== undefined &&
                  ecab?.gain !== null &&
                  ecab?.gain !== undefined
                ) {
                  return {
                    pct_errors_caught: ecab.pct_errors_caught,
                    gain: ecab.gain,
                    display: `${(ecab.pct_errors_caught * 100).toFixed(0)}% (${ecab.gain.toFixed(2)}x)`,
                  };
                }
              }
              return null;
            })(),
            confidenceCoverage: (() => {
              if (testRun.confidenceMetrics) {
                const parsed = parseConfidenceMetrics(testRun.confidenceMetrics);
                if (parsed?.coverage) {
                  return {
                    ratio: parsed.coverage.ratio,
                    fields_with_confidence: parsed.coverage.fields_with_confidence,
                    fields_total: parsed.coverage.fields_total,
                  };
                }
              }
              return null;
            })(),
          },
        ]),
      ),
      configurationDifferences: comparisonData.configs || [],
      accuracyBreakdown: Object.fromEntries(
        Object.entries(completeTestRuns).map(([testRunId, testRun]) => {
          const breakdown = { ...((testRun.accuracyBreakdown || {}) as Record<string, unknown>) };
          // Add weighted overall score to accuracy breakdown. Excluded docs
          // are dropped by ``parseWeightedOverallScoresFinite``.
          const avg = averageWeightedScoreOf(testRun);
          if (avg !== null) {
            breakdown.weightedOverallScore = avg;
          }
          return [testRunId, breakdown];
        }),
      ),
      costBreakdown: Object.fromEntries(
        Object.entries(completeTestRuns).map(([testRunId, testRun]) => [testRunId, testRun.costBreakdown || {}]),
      ),
      fieldMetrics: Object.fromEntries(
        Object.entries(completeTestRuns).map(([testRunId, testRun]) => {
          const fieldMetrics = (testRun.fieldMetrics || {}) as Record<string, unknown>;

          // Merge confidence metrics into field metrics
          if (testRun.confidenceMetrics) {
            const parsed = parseConfidenceMetrics(testRun.confidenceMetrics);
            if (parsed?.fields) {
              const enrichedFields: Record<string, unknown> = {};

              Object.entries(fieldMetrics).forEach(([fieldName, metrics]) => {
                enrichedFields[fieldName] = {
                  ...(metrics as Record<string, unknown>),
                  // Add confidence metrics if available for this field
                  ...(parsed.fields?.[fieldName] && {
                    confidence: parsed.fields[fieldName],
                  }),
                };
              });

              return [testRunId, enrichedFields];
            }
          }

          return [testRunId, fieldMetrics];
        }),
      ),
    };

    const jsonData = JSON.stringify(filteredData, null, 2);
    const blob = new Blob([jsonData], { type: 'application/json' });
    const link = document.createElement('a');
    const url = URL.createObjectURL(blob);
    const now = new Date();
    const timestamp = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(
      2,
      '0',
    )}-${String(now.getHours()).padStart(2, '0')}-${String(now.getMinutes()).padStart(2, '0')}-${String(now.getSeconds()).padStart(
      2,
      '0',
    )}`;
    link.setAttribute('href', url);
    link.setAttribute('download', `test-comparison-${timestamp}.json`);
    link.style.visibility = 'hidden';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
  };

  if (comparing) {
    return <ProgressBar status="in-progress" label={intl.formatMessage(messages.loading)} value={currentAttempt * 20} />;
  }

  if (!comparisonData) {
    return (
      <Container header={<TestStudioHeader title={intl.formatMessage(messages.title)} />}>
        <Box>
          <FormattedMessage {...messages.noData} />
        </Box>
      </Container>
    );
  }

  if (comparisonData.error !== undefined) {
    return (
      <Container header={<TestStudioHeader title={intl.formatMessage(messages.title)} />}>
        <Box>
          <FormattedMessage {...messages.error} values={{ error: comparisonData.error || intl.formatMessage(messages.errorFallback) }} />
        </Box>
      </Container>
    );
  }

  // Debug logging
  console.log('Comparison data structure:', comparisonData);
  console.log('Metrics structure:', comparisonData.metrics);

  // Filter out incomplete test runs (include COMPLETE and PARTIAL_COMPLETE).
  // Also strip ``_``-prefixed sentinel keys — this dict feeds the
  // Comparator-Changes panel column layout, the ``fieldMetrics`` export,
  // and the same-test-set check below; leaking the ``_comparator_diff``
  // sentinel into any of them would corrupt the render. Matches the
  // filter shape used by ``hasIncompleteRuns`` and the two downloaders.
  const completeTestRuns = comparisonData.metrics
    ? Object.fromEntries(
        Object.entries(comparisonData.metrics)
          .filter(([key]) => !key.startsWith('_'))
          .filter(([, testRun]) => testRun.status === 'COMPLETE' || testRun.status === 'PARTIAL_COMPLETE'),
      )
    : {};

  // Sentinel keys planted by the resolver (e.g. ``_comparator_diff``) live in
  // the metrics payload alongside real test-run entries but carry no
  // ``status`` field. Filter them by key prefix before checking run
  // completeness — otherwise ``undefined !== 'COMPLETE'`` is true and
  // would spuriously flag "incomplete runs" whenever the diff sentinel is
  // present.
  const hasIncompleteRuns = comparisonData.metrics
    ? Object.entries(comparisonData.metrics)
        .filter(([key]) => !key.startsWith('_'))
        .some(([, testRun]) => testRun.status !== 'COMPLETE' && testRun.status !== 'PARTIAL_COMPLETE')
    : false;

  // Comparator Changes payload planted by the resolver at
  // ``metrics._comparator_diff``. When two runs applied the same comparator +
  // threshold + source to every attribute, this is an empty array and the
  // panel is hidden.
  const comparatorDiff = ((comparisonData.metrics as Record<string, unknown> | undefined)?._comparator_diff ?? []) as Array<{
    attribute: string;
    entries: Record<string, { comparator?: string; threshold?: number; source?: string; why?: string[] } | null>;
  }>;

  // Same guard as the per-field metrics panel further down (line ~1810):
  // per-attribute comparison across DIFFERENT test sets is meaningless
  // because the two schemas are unrelated, so the diff would just enumerate
  // every attribute as one-sided "schema-shape drift". Only surface the
  // panel when EVERY run has a defined, non-empty testSetName AND all
  // runs share the same one. A previous version filtered undefined
  // testSetNames out before the size check, so a run with a missing
  // testSetName merged with a run that had one collapsed to size 1 and
  // spuriously rendered the panel.
  const comparatorDiffTestSetNamesRaw = Object.values(completeTestRuns).map((run) => (run.testSetName as string | undefined) ?? '');
  const comparatorDiffSameTestSet =
    comparatorDiffTestSetNamesRaw.length > 0 &&
    comparatorDiffTestSetNamesRaw.every((n) => n !== '') &&
    new Set(comparatorDiffTestSetNamesRaw).size === 1;

  const downloadButton = (
    <ButtonDropdown
      variant="normal"
      ariaLabel={intl.formatMessage(messages.download)}
      {...({ iconName: 'download' } as Record<string, unknown>)}
      items={[
        { id: 'csv', text: 'CSV' },
        { id: 'json', text: 'JSON' },
      ]}
      onItemClick={({ detail }) => {
        if (detail.id === 'csv') {
          downloadToCsv();
        } else if (detail.id === 'json') {
          downloadToJson();
        }
      }}
    ></ButtonDropdown>
  );

  return (
    <Container
      header={
        <TestStudioHeader
          title={intl.formatMessage(messages.titleWithCount, { count: Object.keys(completeTestRuns).length })}
          showPrintButton={true}
          additionalActions={[downloadButton]}
        />
      }
    >
      <SpaceBetween direction="vertical" size="l">
        <ComparisonOmittedDetailNotice runs={Object.entries(completeTestRuns).map(([testRunId, testRun]) => ({ ...testRun, testRunId }))} />
        {/* Performance Metrics */}
        <Box>
          <Header variant="h3">
            <FormattedMessage {...messages.performanceHeader} />
          </Header>
          {hasIncompleteRuns && (
            <Box variant="awsui-key-label" color="text-status-warning" padding="s">
              <FormattedMessage {...messages.incompleteRuns} />
            </Box>
          )}
          {Object.keys(completeTestRuns).length > 0 ? (
            <Table
              resizableColumns
              contentDensity="compact"
              wrapLines={preferences.wrapLines}
              preferences={<TestComparisonPreferences preferences={preferences} setPreferences={setPreferences} />}
              items={[
                {
                  metric: intl.formatMessage(messages.rowTestSet),
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => [testRunId, testRun.testSetName || na]),
                  ),
                },
                {
                  metric: intl.formatMessage(messages.rowContext),
                  ...Object.fromEntries(Object.entries(completeTestRuns).map(([testRunId, testRun]) => [testRunId, testRun.context || na])),
                },
                {
                  metric: intl.formatMessage(messages.rowConfigProfile),
                  metricKey: 'config-profile',
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => [
                      testRunId,
                      // A run that names no profile reads N/A in the UI's language.
                      testRun.configVersion
                        ? formatConfigVersionLink(
                            testRun.configVersion as string,
                            versions as unknown as UtilsConfigVersion[],
                            undefined,
                            testRun.configRevision as number | undefined,
                            linkConfiguration,
                          )
                        : na,
                    ]),
                  ),
                },
                {
                  metric: intl.formatMessage(messages.rowFilesProcessed),
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => [testRunId, testRun.filesCount ?? na]),
                  ),
                },
                {
                  metric: intl.formatMessage(messages.rowFilesCompleted),
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => [testRunId, testRun.completedFiles ?? na]),
                  ),
                },
                {
                  metric: intl.formatMessage(messages.rowFilesFailed),
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => [testRunId, testRun.failedFiles ?? na]),
                  ),
                },
                {
                  metric: intl.formatMessage(messages.rowTotalCost),
                  metricKey: 'total-cost',
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => [
                      testRunId,
                      testRun.totalCost !== null && testRun.totalCost !== undefined
                        ? formatUsDollars(Number(testRun.totalCost), { fractionDigits: 4 })
                        : na,
                    ]),
                  ),
                },
                {
                  metric: intl.formatMessage(messages.rowAvgCostPerPage),
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => {
                      const avg = calculateAvgCostPerPage(testRun.totalCost as number, testRun.costBreakdown as CostBreakdown);
                      return [testRunId, avg !== null ? formatUsDollars(avg, { fractionDigits: 4 }) : na];
                    }),
                  ),
                },
                {
                  metric: (
                    <>
                      <FormattedMessage {...messages.rowAverageAccuracy} />
                      <MetricInfo metric="Avg Accuracy" />
                    </>
                  ),
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => [
                      testRunId,
                      testRun.overallAccuracy !== null && testRun.overallAccuracy !== undefined
                        ? formatFixed(Number(testRun.overallAccuracy), 3)
                        : na,
                    ]),
                  ),
                },
                {
                  metric: (
                    <>
                      <FormattedMessage {...messages.rowAverageWeightedScore} />
                      <MetricInfo metric="Avg Weighted Score" />
                    </>
                  ),
                  metricKey: 'average-weighted-score',
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => {
                      const avg = averageWeightedScoreOf(testRun);
                      return [testRunId, avg !== null ? avg.toFixed(3) : na];
                    }),
                  ),
                },
                {
                  metric: (
                    <>
                      <FormattedMessage {...messages.rowAverageConfidence} />
                      <MetricInfo metric="Avg Confidence" />
                    </>
                  ),
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => [
                      testRunId,
                      testRun.averageConfidence !== null && testRun.averageConfidence !== undefined
                        ? formatPercent(Number(testRun.averageConfidence), { fractionDigits: 1 })
                        : na,
                    ]),
                  ),
                },
                {
                  metric: intl.formatMessage(messages.rowDuration),
                  ...Object.fromEntries(Object.entries(completeTestRuns).map(([testRunId, testRun]) => [testRunId, durationOf(testRun)])),
                },
              ]}
              columnDefinitions={[
                {
                  id: 'metric',
                  header: intl.formatMessage(messages.columnMetric),
                  cell: (item: Record<string, unknown>) => item.metric as React.ReactNode,
                  width: 260,
                },
                ...Object.keys(completeTestRuns).map((testRunId) => ({
                  id: testRunId,
                  header: createTestRunHeader(testRunId, true),
                  cell: (item: Record<string, unknown>) => {
                    const value = item[testRunId];
                    let style = {};

                    if (item.metricKey === 'total-cost') {
                      // Graded from the runs' numbers, not from the formatted cells.
                      style = getCostColorGrade(totalCostOf(completeTestRuns[testRunId]), Object.values(completeTestRuns).map(totalCostOf));
                    } else if (item.metricKey === 'average-weighted-score') {
                      const allScores = Object.keys(completeTestRuns).map((id) => item[id]);
                      style = getScoreColorGrade(value, allScores);
                    }

                    return (
                      <span style={{ ...style, WebkitPrintColorAdjust: 'exact', colorAdjust: 'exact' }}>
                        {item.metricKey === 'config-profile' ? (value as React.ReactNode) : String(value)}
                      </span>
                    );
                  },
                })),
              ]}
              variant="embedded"
            />
          ) : (
            <Box>
              <FormattedMessage {...messages.noCompletedRuns} />
            </Box>
          )}
        </Box>

        {/* Lowest Scoring Documents Across Tests */}
        <Container
          header={
            <Header
              actions={
                <Select
                  selectedOption={lowestScoreCount}
                  onChange={({ detail }) => setLowestScoreCount(detail.selectedOption as Record<string, unknown>)}
                  options={[
                    { label: '5', value: '5' },
                    { label: '10', value: '10' },
                    { label: '20', value: '20' },
                    { label: '50', value: '50' },
                  ]}
                  placeholder={intl.formatMessage(messages.lowestSelectCount)}
                />
              }
            >
              <FormattedMessage {...messages.lowestHeader} />
            </Header>
          }
        >
          {(() => {
            const testRunIds = Object.keys(completeTestRuns);

            // Get lowest scoring documents from each test run. Excluded docs
            // (no extractable schema) are dropped by
            // ``parseWeightedOverallScoresFinite`` so they can't rank first as
            // "null.toFixed(3)".
            const getLowestDocs = (testRun: Record<string, unknown>) => {
              if (!testRun?.weightedOverallScores) return [];

              return Object.entries(parseWeightedOverallScoresFinite(testRun.weightedOverallScores as string))
                .map(([docId, score]) => ({ docId, score }))
                .sort((a, b) => a.score - b.score)
                .slice(0, Number(lowestScoreCount.value));
            };

            const allTestDocs = testRunIds.map((testRunId) => getLowestDocs(completeTestRuns[testRunId]));
            const maxRows = Math.max(...allTestDocs.map((docs) => docs.length));

            // Create table items with T1 and T2 columns
            const tableItems: Record<string, unknown>[] = Array.from({ length: maxRows }, (_, index) => {
              const item: Record<string, unknown> = { index };
              testRunIds.forEach((testRunId, testIndex) => {
                item[`t${testIndex + 1}Doc`] = allTestDocs[testIndex][index];
              });
              return item;
            });

            // Helper function to extract filename from document ID
            const getDocumentFilename = (docId: string): string => {
              return (docId.split('/').pop() ?? docId).split('\\').pop() ?? docId; // Handle both / and \ separators
            };

            // Helper to get doc from item
            const getDoc = (item: Record<string, unknown>, testIndex: number): { docId: string; score: number } | undefined =>
              item[`t${testIndex + 1}Doc`] as { docId: string; score: number } | undefined;

            // Create color mapping for matching document filenames
            const getDocumentColor = (docId: string): string => {
              const filename = getDocumentFilename(docId);

              // Count how many test runs have this filename
              let matchCount = 0;
              tableItems.forEach((item) => {
                testRunIds.forEach((_, testIndex) => {
                  const doc = getDoc(item, testIndex);
                  if (doc && getDocumentFilename(doc.docId) === filename) {
                    matchCount++;
                  }
                });
              });

              // Only color if document appears in multiple test runs
              if (matchCount <= 1) return 'transparent';

              const colors = ['#e3f2fd', '#f3e5f5', '#e8f5e8', '#fff3e0', '#fce4ec', '#e0f2f1', '#f1f8e9', '#fff8e1', '#e8eaf6', '#fafafa'];

              // Get all matching filenames
              const matchingFilenames = new Set<string>();
              tableItems.forEach((item) => {
                testRunIds.forEach((_, testIndex) => {
                  const doc = getDoc(item, testIndex);
                  if (doc) {
                    const fname = getDocumentFilename(doc.docId);
                    // Count occurrences of this filename
                    let count = 0;
                    tableItems.forEach((innerItem) => {
                      testRunIds.forEach((__, innerTestIndex) => {
                        const innerDoc = getDoc(innerItem, innerTestIndex);
                        if (innerDoc && getDocumentFilename(innerDoc.docId) === fname) {
                          count++;
                        }
                      });
                    });
                    if (count > 1) matchingFilenames.add(fname);
                  }
                });
              });

              const filenameArray = Array.from(matchingFilenames).sort();
              const colorIndex = filenameArray.indexOf(filename) % colors.length;
              return colors[colorIndex];
            };

            return tableItems.length > 0 ? (
              <Table
                resizableColumns
                wrapLines={preferences.wrapLines}
                preferences={<div />}
                items={tableItems}
                columnDefinitions={testRunIds.map((testRunId, index) => ({
                  id: `t${index + 1}`,
                  header: createTestRunHeader(testRunId, true),
                  width: 400,
                  cell: (item: Record<string, unknown>) => {
                    const doc = item[`t${index + 1}Doc`] as { docId: string; score: number } | undefined;
                    return doc ? (
                      <div
                        style={{
                          textAlign: 'left',
                          backgroundColor: getDocumentColor(doc.docId),
                          padding: '8px',
                          borderRadius: '4px',
                          WebkitPrintColorAdjust: 'exact',
                          colorAdjust: 'exact',
                        }}
                      >
                        <Button
                          variant="link"
                          onClick={() => {
                            const urlPath = doc.docId.replace(/\//g, '%252F'); // nosemgrep: javascript.lang.security.audit.incomplete-sanitization.incomplete-sanitization - Intentional double-encoding for hash routing; decoded by DocumentDetails
                            window.open(`#/documents/${urlPath}`, '_blank');
                          }}
                        >
                          {doc.docId}
                        </Button>
                        <div style={{ fontSize: '12px', color: colorTextBodySecondary }}>
                          <FormattedMessage {...messages.lowestScore} values={{ score: formatFixed(doc.score, 3) }} />
                        </div>
                      </div>
                    ) : (
                      ''
                    );
                  },
                }))}
                variant="embedded"
                contentDensity="compact"
              />
            ) : (
              <Box>
                <FormattedMessage {...messages.lowestEmpty} />
              </Box>
            );
          })()}
        </Container>

        {/* Breakdown Tables */}
        <SpaceBetween direction="vertical" size="l">
          {/* Configuration Comparison */}
          <Container
            header={
              <Header variant="h3">
                <FormattedMessage {...messages.configHeader} />
              </Header>
            }
          >
            {(() => {
              if (!comparisonData.configs || comparisonData.configs.length === 0) {
                return (
                  <Box>
                    <FormattedMessage {...messages.configEmpty} />
                  </Box>
                );
              }

              return (
                <Table
                  resizableColumns
                  wrapLines={preferences.wrapLines}
                  preferences={<div />}
                  items={comparisonData.configs.map((config) => {
                    const values = parseConfigSettingValues(config.values as string);
                    return {
                      setting: config.setting,
                      ...values, // Spread the values object to create columns for each test run
                    };
                  })}
                  columnDefinitions={[
                    {
                      id: 'setting',
                      header: intl.formatMessage(messages.configColumnSetting),
                      cell: (item: Record<string, unknown>) => String(item.setting),
                      width: 200,
                    },
                    ...Object.keys(completeTestRuns).map((testRunId) => ({
                      id: testRunId,
                      header: createTestRunHeader(testRunId, true),
                      cell: (item: Record<string, unknown>) => String(item[testRunId] ?? na),
                    })),
                  ]}
                  variant="embedded"
                />
              );
            })()}
          </Container>

          {/* Comparator Changes panel — surfaces attributes whose applied
              comparator, threshold or source ("configured" vs
              "auto-inferred") differs between runs. Hidden when nothing
              differs so it doesn't add noise to the common case.
              Rendered right after Configuration Comparison because it
              reflects a downstream effect of config changes on Stickler's
              per-field decisions — the same "what changed between runs"
              theme, just at the comparator layer. */}
          {comparatorDiff.length > 0 && comparatorDiffSameTestSet && (
            <Container
              header={
                <Header variant="h3" description={intl.formatMessage(messages.comparatorDescription)}>
                  <FormattedMessage {...messages.comparatorHeader} />
                </Header>
              }
            >
              <Table<{
                attribute: string;
                entries: Record<string, { comparator?: string; threshold?: number; source?: string; why?: string[] } | null>;
              }>
                resizableColumns
                wrapLines={preferences.wrapLines}
                variant="embedded"
                items={comparatorDiff}
                columnDefinitions={[
                  {
                    id: 'attribute',
                    header: intl.formatMessage(messages.comparatorColumnAttribute),
                    cell: (item) => String(item.attribute),
                    width: 260,
                  },
                  ...Object.keys(completeTestRuns).map((testRunId) => ({
                    id: testRunId,
                    header: createTestRunHeader(testRunId, true),
                    cell: (item: {
                      entries: Record<string, { comparator?: string; threshold?: number; source?: string; why?: string[] } | null>;
                    }) => {
                      const entry = item.entries?.[testRunId];
                      if (!entry) return <Box color="text-status-inactive">—</Box>;
                      const method = entry.comparator ?? 'unknown';
                      const threshold =
                        entry.threshold !== undefined && entry.threshold !== null ? ` @ ${formatFixed(Number(entry.threshold), 2)}` : '';
                      const source = entry.source ? ` (${entry.source})` : '';
                      // Tooltip carries Stickler's decision trace (``why``)
                      // for auto-inferred rows; ``title`` is the lightest-
                      // weight native tooltip and doesn't need a Popover
                      // dependency for what is at most a two-line trace.
                      const why = Array.isArray(entry.why) ? entry.why.join('\n') : '';
                      return (
                        <span title={why || undefined}>
                          {method}
                          {threshold}
                          <span style={{ color: colorTextBodySecondary }}>{source}</span>
                        </span>
                      );
                    },
                  })),
                ]}
              />
            </Container>
          )}

          {/* Average Accuracy and Split Metrics Comparison */}
          <Container
            header={
              <Header variant="h3">
                <FormattedMessage {...messages.accuracyHeader} />
              </Header>
            }
          >
            {(() => {
              const hasAccuracyData = Object.values(completeTestRuns).some((testRun) =>
                withMeasuredValues(testRun.accuracyBreakdown as Record<string, unknown> | null | undefined),
              );
              const hasSplitData = Object.values(completeTestRuns).some((testRun) =>
                withMeasuredValues(testRun.splitClassificationMetrics as Record<string, unknown> | null | undefined, isSplitRateKey),
              );

              if (!hasAccuracyData && !hasSplitData) {
                return (
                  <Box>
                    <FormattedMessage {...messages.accuracyEmpty} />
                  </Box>
                );
              }

              const mainItems = [];

              // Add weighted overall score
              mainItems.push({
                metric: (
                  <>
                    <FormattedMessage {...messages.rowWeightedOverallScore} values={{ group: metricGroup }} />
                    <MetricInfo metric="Avg Weighted Score" />
                  </>
                ),
                ...Object.fromEntries(
                  Object.entries(completeTestRuns).map(([testRunId, testRun]) => {
                    const avg = averageWeightedScoreOf(testRun);
                    return [testRunId, avg !== null ? formatFixed(avg, 3) : na];
                  }),
                ),
              });

              // Add Page Level Accuracy and Split Accuracy With Order
              if (hasSplitData) {
                mainItems.push({
                  metric: (
                    <>
                      <FormattedMessage {...messages.rowPageLevelAccuracy} values={{ group: metricGroup }} />
                      <MetricInfo metric="Page Level Accuracy" />
                    </>
                  ),
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => {
                      const splitMetrics = testRun.splitClassificationMetrics || {};
                      const value = (splitMetrics as Record<string, unknown>).page_level_accuracy;
                      const displayValue = metricText(value, fixed3, intl);
                      return [testRunId, displayValue];
                    }),
                  ),
                });

                mainItems.push({
                  metric: (
                    <>
                      <FormattedMessage {...messages.rowSplitAccuracyWithOrder} values={{ group: metricGroup }} />
                      <MetricInfo metric="Split Accuracy With Order" />
                    </>
                  ),
                  ...Object.fromEntries(
                    Object.entries(completeTestRuns).map(([testRunId, testRun]) => {
                      const splitMetrics = testRun.splitClassificationMetrics || {};
                      const value = (splitMetrics as Record<string, unknown>).split_accuracy_with_order;
                      const displayValue = metricText(value, fixed3, intl);
                      return [testRunId, displayValue];
                    }),
                  ),
                });
              }

              return (
                <>
                  <Table
                    resizableColumns
                    wrapLines={preferences.wrapLines}
                    preferences={<div />}
                    items={mainItems}
                    columnDefinitions={[
                      {
                        id: 'metric',
                        header: intl.formatMessage(messages.columnMetric),
                        cell: (item: Record<string, unknown>) => item.metric as React.ReactNode,
                        width: 410,
                      },
                      ...Object.keys(completeTestRuns).map((testRunId) => ({
                        id: testRunId,
                        header: createTestRunHeader(testRunId, true),
                        cell: (item: Record<string, unknown>) => String(item[testRunId] ?? ''),
                        width: 200,
                      })),
                    ]}
                    variant="embedded"
                  />

                  {/* Additional Metrics in collapsible section */}
                  <ExpandableSection headerText={intl.formatMessage(messages.additionalMetrics)}>
                    <Container>
                      <Table
                        resizableColumns
                        wrapLines={preferences.wrapLines}
                        preferences={<div />}
                        items={[
                          // All accuracy breakdown metrics
                          ...(hasAccuracyData
                            ? (() => {
                                const allAccuracyMetrics = new Set();
                                Object.values(completeTestRuns).forEach((testRun) => {
                                  if (testRun.accuracyBreakdown) {
                                    Object.keys(testRun.accuracyBreakdown).forEach((metric) => {
                                      allAccuracyMetrics.add(metric);
                                    });
                                  }
                                });

                                return Array.from(allAccuracyMetrics).map((metricKey) => {
                                  const displayName = String(metricKey)
                                    .replace(/_/g, ' ')
                                    .replace(/\b\w/g, (l) => l.toUpperCase());
                                  // Map backend keys to MetricInfo keys
                                  const extendedMetricMap: Record<
                                    string,
                                    | 'Accuracy'
                                    | 'Precision'
                                    | 'Recall'
                                    | 'F1'
                                    | 'False Alarm Rate'
                                    | 'False Discovery Rate'
                                    | 'Avg Accuracy'
                                    | 'Avg Confidence'
                                  > = {
                                    average_accuracy: 'Avg Accuracy',
                                    avg_confidence: 'Avg Confidence',
                                    f1_score: 'F1',
                                    false_alarm_rate: 'False Alarm Rate',
                                    false_discovery_rate: 'False Discovery Rate',
                                    ...ACCURACY_METRIC_MAP,
                                  };
                                  const mappedMetric = extendedMetricMap[String(metricKey)];

                                  return {
                                    metric: (
                                      <>
                                        <FormattedMessage
                                          {...messages.rowExtractionMetric}
                                          values={{ group: metricGroup, name: displayName }}
                                        />
                                        {mappedMetric && <MetricInfo metric={mappedMetric} />}
                                      </>
                                    ),
                                    ...Object.fromEntries(
                                      Object.entries(completeTestRuns).map(([testRunId, testRun]) => {
                                        const accuracyBreakdown = (testRun.accuracyBreakdown || {}) as Record<string, number>;
                                        const value = accuracyBreakdown[metricKey as string];
                                        const displayValue = metricText(value, fixed3, intl);
                                        return [testRunId, displayValue];
                                      }),
                                    ),
                                  };
                                });
                              })()
                            : []),
                          // Remaining split classification metrics (excluding main ones)
                          ...(hasSplitData
                            ? (() => {
                                const allSplitMetrics = new Set();
                                Object.values(completeTestRuns).forEach((testRun) => {
                                  if (testRun.splitClassificationMetrics) {
                                    Object.keys(testRun.splitClassificationMetrics)
                                      .filter((key) => key !== 'page_level_accuracy' && key !== 'split_accuracy_with_order')
                                      .forEach((metric) => {
                                        allSplitMetrics.add(metric);
                                      });
                                  }
                                });

                                return Array.from(allSplitMetrics).map((metricKey) => {
                                  const displayName = String(metricKey)
                                    .replace(/_/g, ' ')
                                    .replace(/\b\w/g, (l) => l.toUpperCase());
                                  // Map backend keys to MetricInfo keys
                                  const mappedMetric = SPLIT_METRIC_MAP[String(metricKey)];

                                  return {
                                    metric: (
                                      <>
                                        <FormattedMessage
                                          {...messages.rowClassificationMetric}
                                          values={{ group: metricGroup, name: displayName }}
                                        />
                                        {mappedMetric && <MetricInfo metric={mappedMetric} />}
                                      </>
                                    ),
                                    ...Object.fromEntries(
                                      Object.entries(completeTestRuns).map(([testRunId, testRun]) => {
                                        const splitMetrics = testRun.splitClassificationMetrics || {};
                                        const value = (splitMetrics as Record<string, unknown>)[metricKey as string];
                                        const displayValue = isSplitRateKey(String(metricKey))
                                          ? metricText(value, fixed3, intl)
                                          : value !== null && value !== undefined
                                            ? String(value)
                                            : '0';
                                        return [testRunId, displayValue];
                                      }),
                                    ),
                                  };
                                });
                              })()
                            : []),
                          // Confidence metrics (overall)
                          ...(() => {
                            const confidenceMetricKeys = [
                              { key: 'auroc', label: messages.rowAuroc, metricName: 'AUROC' as const },
                              { key: 'ece', label: messages.rowEce, metricName: 'ECE' as const },
                              { key: 'brier', label: messages.rowBrier, metricName: 'Brier' as const },
                              { key: 'ecarb_30', label: messages.rowEcarb30, metricName: 'ECARB@30' as const },
                            ];

                            const metrics = confidenceMetricKeys
                              .map(({ key, label, metricName }) => {
                                const row: Record<string, unknown> = {
                                  metric: (
                                    <>
                                      <FormattedMessage {...label} values={{ group: metricGroup }} />
                                      <MetricInfo metric={metricName} />
                                    </>
                                  ),
                                };

                                let hasAnyValue = false;
                                Object.entries(completeTestRuns).forEach(([testRunId, testRun]) => {
                                  if (testRun.confidenceMetrics) {
                                    const parsed = parseConfidenceMetrics(testRun.confidenceMetrics);

                                    if (key === 'ecarb_30') {
                                      // Handle ECARB@30 with nested budgets structure
                                      const ecab = (
                                        parsed?.overall?.error_capture_at_budget as {
                                          budgets?: Record<string, { pct_errors_caught?: number; gain?: number }>;
                                        }
                                      )?.budgets?.['0.30'];
                                      if (
                                        ecab &&
                                        ecab.pct_errors_caught !== null &&
                                        ecab.pct_errors_caught !== undefined &&
                                        ecab.gain !== null &&
                                        ecab.gain !== undefined
                                      ) {
                                        row[testRunId] = intl.formatMessage(messages.ecarbValue, {
                                          percent: formatPercent(ecab.pct_errors_caught, { fractionDigits: 0 }),
                                          gain: formatFixed(ecab.gain, 2),
                                        });
                                        hasAnyValue = true;
                                      } else {
                                        row[testRunId] = na;
                                      }
                                    } else {
                                      // Handle standard metrics with .value
                                      const overallMetric =
                                        parsed?.overall && (parsed.overall as Record<string, { value?: number | null }>)[key];
                                      const value = overallMetric?.value;
                                      if (value !== null && value !== undefined) {
                                        row[testRunId] = formatFixed(Number(value), 3);
                                        hasAnyValue = true;
                                      } else {
                                        row[testRunId] = na;
                                      }
                                    }
                                  } else {
                                    row[testRunId] = na;
                                  }
                                });

                                // Only include this metric if at least one test run has a value
                                return hasAnyValue ? row : null;
                              })
                              .filter((row) => row !== null);

                            // Add Coverage Ratio
                            const coverageRow: Record<string, unknown> = {
                              metric: (
                                <>
                                  <FormattedMessage {...messages.rowCoverageRatio} values={{ group: metricGroup }} />
                                  <MetricInfo metric="Coverage Ratio" />
                                </>
                              ),
                            };

                            let hasCoverage = false;
                            Object.entries(completeTestRuns).forEach(([testRunId, testRun]) => {
                              if (testRun.confidenceMetrics) {
                                const parsed = parseConfidenceMetrics(testRun.confidenceMetrics);
                                const coverage = parsed?.coverage;
                                if (coverage && coverage.ratio !== null && coverage.ratio !== undefined) {
                                  coverageRow[testRunId] = intl.formatMessage(messages.coverageValue, {
                                    percent: formatPercent(coverage.ratio, { fractionDigits: 1 }),
                                    withConfidence: coverage.fields_with_confidence,
                                    total: coverage.fields_total,
                                  });
                                  hasCoverage = true;
                                } else {
                                  coverageRow[testRunId] = na;
                                }
                              } else {
                                coverageRow[testRunId] = na;
                              }
                            });

                            if (hasCoverage) {
                              metrics.push(coverageRow);
                            }

                            return metrics;
                          })(),
                        ]}
                        columnDefinitions={[
                          {
                            id: 'metric',
                            header: intl.formatMessage(messages.columnMetric),
                            cell: (item: Record<string, unknown>) => item.metric as React.ReactNode,
                            width: 410,
                          },
                          ...Object.keys(completeTestRuns).map((testRunId) => ({
                            id: testRunId,
                            header: createTestRunHeader(testRunId, true),
                            cell: (item: Record<string, unknown>) => String(item[testRunId] ?? ''),
                            width: 200,
                          })),
                        ]}
                        variant="embedded"
                      />
                    </Container>
                  </ExpandableSection>
                </>
              );
            })()}
          </Container>

          {/* Field Level Metrics Comparison - only when comparing same test set */}
          {(() => {
            const testSetNames = new Set(Object.values(completeTestRuns).map((r) => r.testSetName));
            const isSameTestSet = testSetNames.size === 1;
            const hasFieldData = Object.values(completeTestRuns).some(hasFieldMetricEntries);

            if (!isSameTestSet || !hasFieldData) return null;

            // Parse confidence metrics for each test run
            const confidenceDataMap: Record<string, ReturnType<typeof parseConfidenceMetrics>> = {};
            Object.entries(completeTestRuns).forEach(([testRunId, testRun]) => {
              if (testRun.confidenceMetrics) {
                const parsed = parseConfidenceMetrics(testRun.confidenceMetrics);
                if (parsed) {
                  confidenceDataMap[testRunId] = parsed;
                }
              }
            });

            // Check if any test run has confidence data
            const hasConfidenceData = Object.values(confidenceDataMap).some(
              (data) => data && data.fields && Object.keys(data.fields).length > 0,
            );

            // Collect all unique field names
            const allFieldNames = new Set<string>();
            Object.values(completeTestRuns).forEach((testRun) => {
              if (testRun.fieldMetrics) {
                Object.keys(testRun.fieldMetrics as Record<string, unknown>).forEach((f) => allFieldNames.add(f));
              }
            });

            const computeMetric = (m: Record<string, number> | undefined) => {
              if (!m) return { accuracy: na, precision: na, recall: na };
              const tp = m.tp ?? 0;
              const fp = m.fp ?? 0;
              const tn = m.tn ?? 0;
              const fn = m.fn ?? 0;
              const total = tp + fp + tn + fn;
              return {
                accuracy: total > 0 ? ((tp + tn) / total).toFixed(3) : na,
                precision: tp + fp > 0 ? (tp / (tp + fp)).toFixed(3) : na,
                recall: tp + fn > 0 ? (tp / (tp + fn)).toFixed(3) : na,
              };
            };

            const tableItems = Array.from(allFieldNames)
              .sort()
              .map((fieldName) => {
                const row: Record<string, unknown> = { fieldName };
                Object.entries(completeTestRuns).forEach(([testRunId, testRun]) => {
                  const fm = testRun.fieldMetrics as Record<string, Record<string, number>> | undefined;
                  const m = computeMetric(fm?.[fieldName]);

                  // Get confidence metrics for this field
                  const confData = confidenceDataMap[testRunId];
                  const fieldConf = confData?.fields?.[fieldName];

                  const auroc =
                    fieldConf?.auroc?.value !== undefined && fieldConf.auroc.value !== null ? fieldConf.auroc.value.toFixed(3) : na;
                  const ece = fieldConf?.ece?.value !== undefined && fieldConf.ece.value !== null ? fieldConf.ece.value.toFixed(3) : na;
                  const brier =
                    fieldConf?.brier?.value !== undefined && fieldConf.brier.value !== null ? fieldConf.brier.value.toFixed(3) : na;

                  // Extract ECARB@30
                  const ecabData = (
                    fieldConf?.error_capture_at_budget as { budgets?: Record<string, { pct_errors_caught?: number; gain?: number }> }
                  )?.budgets?.['0.30'];
                  const ecab30 =
                    ecabData &&
                    ecabData.pct_errors_caught !== null &&
                    ecabData.pct_errors_caught !== undefined &&
                    ecabData.gain !== null &&
                    ecabData.gain !== undefined
                      ? intl.formatMessage(messages.ecarbValue, {
                          percent: `${(ecabData.pct_errors_caught * 100).toFixed(0)}%`,
                          gain: ecabData.gain.toFixed(1),
                        })
                      : na;

                  // Combine accuracy and confidence metrics in one column
                  row[testRunId] = hasConfidenceData
                    ? `${m.accuracy} / ${m.precision} / ${m.recall} / ${auroc} / ${ece} / ${brier} / ${ecab30}`
                    : `${m.accuracy} / ${m.precision} / ${m.recall}`;
                  row[`${testRunId}_confidence`] = hasConfidenceData ? `${auroc} / ${ece} / ${brier} / ${ecab30}` : na;
                });
                return row;
              });

            const headerDescription = intl.formatMessage(
              hasConfidenceData ? messages.fieldDescriptionWithConfidence : messages.fieldDescription,
            );

            return (
              <Container
                header={
                  <Header variant="h3" description={headerDescription}>
                    <FormattedMessage {...messages.fieldHeader} />
                  </Header>
                }
              >
                <ExpandableSection
                  headerText={intl.formatMessage(messages.fieldViewDetails, { count: allFieldNames.size })}
                  defaultExpanded={false}
                >
                  <Table
                    resizableColumns
                    wrapLines={preferences.wrapLines}
                    preferences={<div />}
                    items={tableItems}
                    columnDefinitions={[
                      {
                        id: 'fieldName',
                        header: intl.formatMessage(messages.fieldColumnName),
                        cell: (item: Record<string, unknown>) => String(item.fieldName),
                        width: 300,
                      },
                      ...Object.keys(completeTestRuns).map((testRunId) => ({
                        id: testRunId,
                        header: createTestRunHeader(testRunId, true),
                        width: hasConfidenceData ? 350 : 200,
                        cell: (item: Record<string, unknown>) => {
                          const val = String(item[testRunId] ?? na);
                          const allVals = Object.keys(completeTestRuns).map((id) => {
                            const v = String(item[id] ?? na);
                            return v.split('/')[0]?.trim();
                          });
                          const acc = val.split('/')[0]?.trim();
                          const style = getScoreColorGrade(acc, allVals);
                          return (
                            <span style={{ ...style, WebkitPrintColorAdjust: 'exact', colorAdjust: 'exact', fontSize: '0.85em' }}>
                              {val}
                            </span>
                          );
                        },
                      })),
                    ]}
                    variant="embedded"
                    contentDensity="compact"
                  />
                </ExpandableSection>
              </Container>
            );
          })()}

          {/* Cost Comparison */}
          <Container
            header={
              <Header variant="h3">
                <FormattedMessage {...messages.costHeader} />
              </Header>
            }
          >
            {(() => {
              const allCostItems = new Set();

              // Collect all unique cost items
              Object.values(completeTestRuns).forEach((testRun) => {
                if (testRun.costBreakdown) {
                  Object.entries(testRun.costBreakdown).forEach(([context, services]) => {
                    Object.keys(services).forEach((serviceUnit) => {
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

              const tableItems: CostComparisonRow[] = Array.from(allCostItems).map((itemKey) => {
                const [context, serviceApi, unit] = String(itemKey).split('|');
                const row: CostComparisonRow = {
                  context,
                  serviceApi,
                  unit,
                };

                // Add cost for each test run
                Object.entries(completeTestRuns).forEach(([testRunId, testRun]) => {
                  const services =
                    (testRun.costBreakdown as Record<string, Record<string, Record<string, unknown>>> | undefined)?.[context] || {};
                  const serviceKey = Object.keys(services).find((key) => {
                    const lastUnderscoreIndex = key.lastIndexOf('_');
                    const keyServiceApi = key.substring(0, lastUnderscoreIndex);
                    const keyUnit = key.substring(lastUnderscoreIndex + 1);
                    return keyServiceApi === serviceApi && keyUnit === unit;
                  });

                  const details = (serviceKey ? services[serviceKey] : {}) as Record<string, unknown>;
                  const estimatedCost = Number(details.estimated_cost) || 0;
                  row[testRunId] = estimatedCost > 0 ? formatUsDollars(estimatedCost, { fractionDigits: 4 }) : na;
                  row[`${testRunId}__cost`] = estimatedCost;
                });

                return row;
              });

              // Sort by context, then by service/api
              tableItems.sort((a, b) => {
                if (a.context !== b.context) return a.context.localeCompare(b.context);
                return a.serviceApi.localeCompare(b.serviceApi);
              });

              // Add context subtotals
              const finalItems: CostComparisonRow[] = [];
              tableItems.forEach((item, index) => {
                finalItems.push(item);

                // Check if this is the last item for this context
                const nextItem = tableItems[index + 1];
                const isLastInContext = !nextItem || nextItem.context !== item.context;

                if (isLastInContext) {
                  // Calculate subtotal for this context
                  const contextItems = tableItems.filter((i) => i.context === item.context);
                  const subtotalRow: CostComparisonRow = {
                    context: '',
                    serviceApi: intl.formatMessage(messages.costSubtotal, { context: item.context }),
                    unit: '',
                    isSubtotal: true,
                  };

                  Object.keys(completeTestRuns).forEach((testRunId) => {
                    const contextTotal = contextItems.reduce((sum, contextItem) => {
                      const n = contextItem[`${testRunId}__cost`];
                      return typeof n === 'number' ? sum + n : sum;
                    }, 0);
                    subtotalRow[testRunId] = formatUsDollars(contextTotal, { fractionDigits: 4 });
                  });

                  finalItems.push(subtotalRow);
                }
              });

              // Add total row
              const totalRow: CostComparisonRow = {
                context: '',
                serviceApi: intl.formatMessage(messages.costTotal),
                unit: '',
                isTotal: true,
              };

              Object.keys(completeTestRuns).forEach((testRunId) => {
                const grandTotal = tableItems.reduce((sum, item) => {
                  const n = item[`${testRunId}__cost`];
                  return typeof n === 'number' ? sum + n : sum;
                }, 0);
                totalRow[testRunId] = formatUsDollars(grandTotal, { fractionDigits: 4 });
              });

              finalItems.push(totalRow);

              return finalItems.length > 0 ? (
                <Table
                  resizableColumns
                  wrapLines={preferences.wrapLines}
                  preferences={<div />}
                  items={finalItems}
                  columnDefinitions={[
                    {
                      id: 'context',
                      header: intl.formatMessage(messages.columnContext),
                      cell: (item: CostComparisonRow) => (item.isSubtotal || item.isTotal ? '' : item.context),
                      width: 180,
                    },
                    {
                      id: 'serviceApi',
                      header: intl.formatMessage(messages.columnServiceApi),
                      width: 300,
                      cell: (item: CostComparisonRow) => (
                        <span
                          style={{
                            fontWeight: item.isSubtotal || item.isTotal ? 'bold' : 'normal',
                            color: item.isTotal ? colorTextLinkDefault : 'inherit',
                          }}
                        >
                          {item.serviceApi}
                        </span>
                      ),
                    },
                    {
                      id: 'unit',
                      header: intl.formatMessage(messages.columnUnit),
                      cell: (item: CostComparisonRow) => (item.isSubtotal || item.isTotal ? '' : item.unit),
                      width: 200,
                    },
                    ...Object.keys(completeTestRuns).map((testRunId) => ({
                      id: testRunId,
                      header: createTestRunHeader(testRunId, true),
                      width: 100,
                      cell: (item: CostComparisonRow) => (
                        <span
                          style={{
                            fontWeight: item.isSubtotal || item.isTotal ? 'bold' : 'normal',
                            color: item.isTotal ? colorTextLinkDefault : 'inherit',
                          }}
                        >
                          {(item[testRunId] as string) || formatUsDollars(0, { fractionDigits: 4 })}
                        </span>
                      ),
                    })),
                  ]}
                  variant="embedded"
                />
              ) : (
                <Box>
                  <FormattedMessage {...messages.costEmpty} />
                </Box>
              );
            })()}
          </Container>

          {/* Usage Comparison */}
          <Container
            header={
              <Header variant="h3">
                <FormattedMessage {...messages.usageHeader} />
              </Header>
            }
          >
            {(() => {
              const allUsageItems = new Set();

              // Collect all unique usage items
              Object.values(completeTestRuns).forEach((testRun) => {
                if (testRun.costBreakdown) {
                  Object.entries(testRun.costBreakdown).forEach(([context, services]) => {
                    Object.keys(services).forEach((serviceUnit) => {
                      const lastUnderscoreIndex = serviceUnit.lastIndexOf('_');
                      const serviceApi = serviceUnit.substring(0, lastUnderscoreIndex);
                      const unit = serviceUnit.substring(lastUnderscoreIndex + 1);
                      const [service, ...apiParts] = serviceApi.split('/');
                      const api = apiParts.join('/');
                      allUsageItems.add(`${context}|${service}/${api}|${unit}`);
                    });
                  });
                }
              });

              const tableItems: Record<string, string>[] = Array.from(allUsageItems).map((itemKey) => {
                const [context, serviceApi, unit] = String(itemKey).split('|');
                const row: Record<string, string> = {
                  context,
                  serviceApi,
                  unit,
                };

                // Add usage value for each test run
                Object.entries(completeTestRuns).forEach(([testRunId, testRun]) => {
                  const services =
                    (testRun.costBreakdown as Record<string, Record<string, Record<string, unknown>>> | undefined)?.[context] || {};
                  const serviceKey = Object.keys(services).find((key) => {
                    const lastUnderscoreIndex = key.lastIndexOf('_');
                    const keyServiceApi = key.substring(0, lastUnderscoreIndex);
                    const keyUnit = key.substring(lastUnderscoreIndex + 1);
                    return keyServiceApi === serviceApi && keyUnit === unit;
                  });

                  const details = (serviceKey ? services[serviceKey] : {}) as Record<string, unknown>;
                  const value = Number(details.value) || 0;
                  row[testRunId] = value > 0 ? formatNumber(value) : na;
                });

                return row;
              });

              // Sort by context, then by service/api
              tableItems.sort((a, b) => {
                if (a.context !== b.context) return a.context.localeCompare(b.context);
                return a.serviceApi.localeCompare(b.serviceApi);
              });

              return tableItems.length > 0 ? (
                <Table
                  resizableColumns
                  wrapLines={preferences.wrapLines}
                  preferences={<div />}
                  items={tableItems}
                  columnDefinitions={[
                    {
                      id: 'context',
                      header: intl.formatMessage(messages.columnContext),
                      cell: (item: Record<string, string>) => item.context,
                      width: 180,
                    },
                    {
                      id: 'serviceApi',
                      header: intl.formatMessage(messages.columnServiceApi),
                      cell: (item: Record<string, string>) => item.serviceApi,
                      width: 300,
                    },
                    {
                      id: 'unit',
                      header: intl.formatMessage(messages.columnUnit),
                      cell: (item: Record<string, string>) => item.unit,
                      width: 200,
                    },
                    ...Object.keys(completeTestRuns).map((testRunId) => ({
                      id: testRunId,
                      header: createTestRunHeader(testRunId, true),
                      width: 150,
                      cell: (item: Record<string, string>) => item[testRunId] || '0',
                    })),
                  ]}
                  variant="embedded"
                />
              ) : (
                <Box>
                  <FormattedMessage {...messages.usageEmpty} />
                </Box>
              );
            })()}
          </Container>
        </SpaceBetween>
      </SpaceBetween>
    </Container>
  );
};

export default TestComparison;
