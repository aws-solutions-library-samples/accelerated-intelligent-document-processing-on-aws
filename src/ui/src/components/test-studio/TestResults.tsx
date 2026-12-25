// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useState, useEffect, useRef } from 'react';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { BarChart, Bar, LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts';
import {
  Container,
  Header,
  SpaceBetween,
  Box,
  ColumnLayout,
  ProgressBar,
  Badge,
  Alert,
  Table,
  Button,
  Modal,
  Textarea,
  FormField,
  Input,
  Select,
  ExpandableSection,
  RadioGroup,
  Pagination,
  Popover,
  TextFilter,
  CollectionPreferences,
} from '@cloudscape-design/components';
import { useCollection } from '@cloudscape-design/collection-hooks';

import yaml from 'js-yaml';
import { generateClient } from '../../api/client-shim';
import { getTestRun, startTestRun, getTestSets } from '../../graphql/generated';
import useUserRole from '../../hooks/use-user-role';
import { CONFIGURATION_ROLES, opensPage } from '../../routes/page-roles';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import TestStudioHeader from './TestStudioHeader';
import TestRunStatusLabel from './TestRunStatusLabel';
import useAppContext from '../../contexts/app';
import { formatConfigVersionLink } from './utils/configVersionUtils';
import MetricInfo, { ACCURACY_METRIC_MAP, SPLIT_METRIC_MAP } from './utils/MetricInfo';
import { accuracyIntervalForField, formatBounds, formatMargin, isLowEvidence } from './accuracyInterval';
import { isSplitRateKey, metricText, withMeasuredValues } from './metricValue';
import ClassificationErrorsPanel from './ClassificationErrorsPanel';
import OmittedDetailNotice from './OmittedDetailNotice';
import RunConfigExportAlert from './RunConfigExportAlert';
import { configForRun, fetchRunConfig, loadRunConfig, type RunConfig, type RunConfigProblem } from './runConfigExport';
import { asFiniteNumber, costCellLabels, formatCostUsd } from './formatCost';
import { getErrorMessage } from '../../utils/errorUtils';
import { emptyValueSummary } from './emptyValueMetrics';
import { useFormatters } from '../../i18n/format';
import {
  parseCostBreakdown,
  averageWeightedScoreOf,
  calculateAvgCostPerPage,
  parseAccuracyBreakdown,
  parseSplitClassificationMetrics,
  parseGradedPacketMetrics,
  parseClassificationErrors,
  parseFieldMetrics,
  parseConfusionMatrix,
  parseConfidenceMetrics,
  parseWeightedOverallScoresFinite,
  parseTestRunConfig,
} from '../../graphql/awsjson-parsers';
import type { GradedPacketMetrics } from '../../graphql/awsjson-types';
import type { TestRunInput } from '../../graphql/generated/schema-types';
import type { SelectProps } from '@cloudscape-design/components';
import { colorTextBodySecondary, colorTextLinkDefault } from '@cloudscape-design/design-tokens';

const client = generateClient();

const messages = defineMessages<{
  confidencePrefix: NoMessageValues;
  aurocIncludingEmpty: NoMessageValues;
  emptyPredictions: NoMessageValues;
  emptyPredictionsValue: { readonly count: number; readonly wrong: number };
  emptyPredictionsValueWithAuroc: { readonly count: number; readonly wrong: number; readonly auroc: string };
  olderSectionsNotScored: { readonly sections: number };
  reRunFailedHeader: NoMessageValues;
  reRunNoTestSet: NoMessageValues;
  reRunInvalidFileCount: NoMessageValues;
  reRunTooManyFiles: { readonly max: number };
  reRunNoRun: NoMessageValues;
  noBreakdown: NoMessageValues;
  breakdownHeader: NoMessageValues;
  metricColumn: NoMessageValues;
  valueColumn: NoMessageValues;
  additionalMetrics: NoMessageValues;
  rowWeightedOverallScore: { readonly group: MessageTag };
  rowPageLevelAccuracy: { readonly group: MessageTag };
  rowSplitAccuracyWithOrder: { readonly group: MessageTag };
  rowExtractionMetric: { readonly group: MessageTag; readonly name: string };
  rowAuroc: { readonly group: MessageTag };
  rowEce: { readonly group: MessageTag };
  rowBrier: { readonly group: MessageTag };
  rowEcarb: { readonly group: MessageTag };
  rowCoverage: { readonly group: MessageTag };
  rowGradedMetric: { readonly group: MessageTag; readonly name: string };
  rowClassificationMetric: { readonly group: MessageTag; readonly name: string };
  ecarbValue: { readonly percent: string; readonly gain: string };
  notAvailable: NoMessageValues;
  fieldMetricsEmpty: NoMessageValues;
  fieldMetricsNoMatch: NoMessageValues;
  colFieldName: NoMessageValues;
  colAccuracy: NoMessageValues;
  colObservations: NoMessageValues;
  colMargin: NoMessageValues;
  colPrecision: NoMessageValues;
  colRecall: NoMessageValues;
  colBrier: NoMessageValues;
  confidenceInterval: { readonly bounds: string };
  intervalNote: { readonly count: number };
  marginLowEvidence: { readonly margin: string };
  fieldMetricsHeader: NoMessageValues;
  viewDetails: NoMessageValues;
  filterAriaLabel: NoMessageValues;
  filterPlaceholder: NoMessageValues;
  collapseAll: NoMessageValues;
  expandAll: NoMessageValues;
  preferencesTitle: NoMessageValues;
  preferencesConfirm: NoMessageValues;
  preferencesCancel: NoMessageValues;
  pageSize: NoMessageValues;
  pageSizeOption: { readonly count: number };
  visibleColumns: NoMessageValues;
  fieldMetricsColumns: NoMessageValues;
  prefAuroc: NoMessageValues;
  prefEcarb: NoMessageValues;
  prefEce: NoMessageValues;
  prefBrier: NoMessageValues;
  costHeader: NoMessageValues;
  costSubtotal: { readonly context: string };
  costTotal: NoMessageValues;
  costContext: NoMessageValues;
  costServiceApi: NoMessageValues;
  costUnit: NoMessageValues;
  costValue: NoMessageValues;
  costUnitCost: NoMessageValues;
  costEstimated: NoMessageValues;
  unknownError: NoMessageValues;
  loading: NoMessageValues;
  title: { readonly runId: string };
  titleWithTestSet: { readonly runId: string; readonly testSetName: string };
  backToResults: NoMessageValues;
  noResults: NoMessageValues;
  reRunButton: NoMessageValues;
  configButton: NoMessageValues;
  context: { readonly context: string };
  filesProcessed: { readonly completed: string; readonly total: string };
  availableHeader: NoMessageValues;
  availableBody: NoMessageValues;
  draftHeader: NoMessageValues;
  draftBody: NoMessageValues;
  evaluationDisabledHeader: NoMessageValues;
  evaluationDisabledBody: { readonly code: MessageTag };
  noAccuracyHeader: NoMessageValues;
  noAccuracyBody: NoMessageValues;
  kpiTotalCost: NoMessageValues;
  kpiAvgCostPerPage: NoMessageValues;
  kpiAvgConfidence: NoMessageValues;
  kpiAvgAccuracy: NoMessageValues;
  kpiAvgWeightedScore: NoMessageValues;
  kpiExcludedDocs: NoMessageValues;
  kpiDuration: NoMessageValues;
  kpiConfigProfile: NoMessageValues;
  durationMinutes: { readonly minutes: number; readonly seconds: number };
  durationSeconds: { readonly seconds: number };
  barChart: NoMessageValues;
  lineChart: NoMessageValues;
  selectChartType: NoMessageValues;
  chartDocuments: { readonly total: number };
  chartDocumentsWithExcluded: { readonly total: number; readonly scored: number; readonly excluded: number };
  chartHeader: { readonly runId: string };
  chartTooltipRange: { readonly count: number; readonly range: string };
  chartTooltipDoc: { readonly docId: string; readonly score: string };
  chartTooltipMore: { readonly count: number };
  chartXAxis: NoMessageValues;
  chartYAxis: NoMessageValues;
  chartScoreRange: { readonly range: string };
  selectCount: NoMessageValues;
  lowestHeader: NoMessageValues;
  colDocumentId: NoMessageValues;
  colWeightedOverallScore: NoMessageValues;
  colScore: NoMessageValues;
  reRunHeader: NoMessageValues;
  reRunCancel: NoMessageValues;
  reRunSubmit: NoMessageValues;
  reRunTestSet: { readonly strong: MessageTag; readonly name: string };
  reRunPattern: { readonly strong: MessageTag; readonly pattern: string };
  reRunFiles: { readonly strong: MessageTag; readonly files: string };
  testSetNotFound: NoMessageValues;
  uploadedFiles: NoMessageValues;
  testSetDeleted: NoMessageValues;
  fileCount: { readonly count: number };
  loadingShort: NoMessageValues;
  numberOfFiles: NoMessageValues;
  numberOfFilesHintMax: { readonly max: number };
  numberOfFilesHint: NoMessageValues;
  numberOfFilesPlaceholder: { readonly max: number };
  reRunContextLabel: NoMessageValues;
  reRunContextDescription: NoMessageValues;
  reRunContextPlaceholder: NoMessageValues;
  rangeHeader: { readonly range: string };
  rangeEmpty: NoMessageValues;
  exportHeader: NoMessageValues;
  exportCancel: NoMessageValues;
  exportSubmit: NoMessageValues;
  exportFormat: NoMessageValues;
  exportFileName: NoMessageValues;
  exportFileNamePlaceholder: NoMessageValues;
}>({
  confidencePrefix: {
    id: 'testStudio.results.confidencePrefix',
    defaultMessage: 'Confidence:',
    description: 'Prefix before a confidence calibration metric name in the test run breakdown table.',
  },
  aurocIncludingEmpty: {
    id: 'testStudio.results.aurocIncludingEmpty',
    defaultMessage: 'AUROC incl. Empty Values',
    description: 'Metric name: AUROC computed over all fields, including fields the extractor returned empty.',
  },
  emptyPredictions: {
    id: 'testStudio.results.emptyPredictions',
    defaultMessage: 'Empty Predictions',
    description: 'Metric name: fields the extractor returned no value for.',
  },
  emptyPredictionsValue: {
    id: 'testStudio.results.emptyPredictionsValue',
    defaultMessage: '{count} ({wrong} wrong)',
    description: '{count} is the number of empty predictions; {wrong} is how many of them had a value in the ground truth.',
  },
  emptyPredictionsValueWithAuroc: {
    id: 'testStudio.results.emptyPredictionsValueWithAuroc',
    defaultMessage: '{count} ({wrong} wrong, AUROC {auroc})',
    description:
      '{count} is the number of empty predictions; {wrong} is how many of them were wrong; {auroc} is the formatted AUROC over those fields alone.',
  },
  olderSectionsNotScored: {
    id: 'testStudio.results.olderSectionsNotScored',
    defaultMessage: '{sections, plural, one {# older section not scored} other {# older sections not scored}}',
    description: 'Appended to the empty-predictions value when some sections were evaluated before this measure existed.',
  },
  reRunFailedHeader: {
    id: 'testStudio.results.reRun.failed.header',
    defaultMessage: 'The test run could not be started',
    description:
      'Header of an error in the Re-Run Test dialog on a test run results page, shown when the user chose Re-Run Test and no new run was started. The body under it says why, and may be a message from the service in English.',
  },
  reRunNoTestSet: {
    id: 'testStudio.results.reRun.noTestSet',
    defaultMessage: 'This test run does not name the test set it ran, so it cannot be run again.',
    description: 'Body of the Re-Run Test dialog error when the test run being re-run has no test set recorded.',
  },
  reRunInvalidFileCount: {
    id: 'testStudio.results.reRun.invalidFileCount',
    defaultMessage: 'Number of files must be a whole number greater than zero.',
    description: 'Body of the Re-Run Test dialog error when the Number of files field does not hold a positive whole number.',
  },
  reRunTooManyFiles: {
    id: 'testStudio.results.reRun.tooManyFiles',
    defaultMessage: 'Number of files cannot be more than {max}, the number of files in the test set.',
    description:
      'Body of the Re-Run Test dialog error when the Number of files field is larger than the test set. {max} is the number of files in the test set.',
  },
  reRunNoRun: {
    id: 'testStudio.results.reRun.noRun',
    defaultMessage: 'The service answered without a new test run. Check Test Executions before you try again.',
    description:
      'Body of the Re-Run Test dialog error when the request to start a test run returned no run. Test Executions is the Test Studio tab that lists test runs.',
  },
  noBreakdown: {
    id: 'testStudio.results.breakdown.empty',
    defaultMessage: 'No breakdown data available',
    description: 'Shown on a test run results page in place of the breakdown tables when the run has no cost, accuracy or field metrics.',
  },
  breakdownHeader: {
    id: 'testStudio.results.breakdown.header',
    defaultMessage: 'Average Accuracy and Split Metrics',
    description: 'Heading of the table of average accuracy and page-split metrics of a test run.',
  },
  metricColumn: {
    id: 'testStudio.results.breakdown.column.metric',
    defaultMessage: 'Metric',
    description: 'Column header: the name of a metric.',
  },
  valueColumn: {
    id: 'testStudio.results.breakdown.column.value',
    defaultMessage: 'Value',
    description: 'Column header: the value of a metric.',
  },
  additionalMetrics: {
    id: 'testStudio.results.breakdown.additionalMetrics',
    defaultMessage: 'Additional Metrics',
    description: 'Header of a collapsible section holding the rest of the test run metrics.',
  },
  rowWeightedOverallScore: {
    id: 'testStudio.results.breakdown.row.weightedOverallScore',
    defaultMessage: '<group>Extraction:</group> Weighted Overall Score',
    description: 'Metric row name. <group> wraps the metric group, shown in grey before the metric name.',
  },
  rowPageLevelAccuracy: {
    id: 'testStudio.results.breakdown.row.pageLevelAccuracy',
    defaultMessage: '<group>Classification:</group> Page Level Accuracy',
    description: 'Metric row name: share of pages given the right class. <group> wraps the metric group, shown in grey.',
  },
  rowSplitAccuracyWithOrder: {
    id: 'testStudio.results.breakdown.row.splitAccuracyWithOrder',
    defaultMessage: '<group>Classification:</group> Split Accuracy With Order',
    description:
      'Metric row name: share of documents split into the right sections in the right order. <group> wraps the metric group, shown in grey.',
  },
  rowExtractionMetric: {
    id: 'testStudio.results.breakdown.row.extractionMetric',
    defaultMessage: '<group>Extraction:</group> {name}',
    description:
      'Metric row name. <group> wraps the metric group, shown in grey; {name} is the metric name as the evaluation service reports it, in English.',
  },
  rowAuroc: {
    id: 'testStudio.results.breakdown.row.auroc',
    defaultMessage: '<group>Confidence:</group> AUROC',
    description:
      'Metric row name; AUROC is an acronym of a confidence metric and stays as it is. <group> wraps the metric group, shown in grey.',
  },
  rowEce: {
    id: 'testStudio.results.breakdown.row.ece',
    defaultMessage: '<group>Confidence:</group> ECE (Calibration Error)',
    description: 'Metric row name; ECE is the acronym of expected calibration error. <group> wraps the metric group, shown in grey.',
  },
  rowBrier: {
    id: 'testStudio.results.breakdown.row.brier',
    defaultMessage: '<group>Confidence:</group> Brier Score',
    description: 'Metric row name; Brier is a person’s name. <group> wraps the metric group, shown in grey.',
  },
  rowEcarb: {
    id: 'testStudio.results.breakdown.row.ecarb30',
    defaultMessage: '<group>Confidence:</group> ECARB@30',
    description:
      'Metric row name; ECARB@30 is the name of a metric (errors caught at a 30% review budget) and stays as it is. <group> wraps the metric group, shown in grey.',
  },
  rowCoverage: {
    id: 'testStudio.results.breakdown.row.coverageRatio',
    defaultMessage: '<group>Confidence:</group> Coverage Ratio',
    description: 'Metric row name: share of fields that have a confidence score. <group> wraps the metric group, shown in grey.',
  },
  rowGradedMetric: {
    id: 'testStudio.results.breakdown.row.gradedMetric',
    defaultMessage: '<group>Classification (graded):</group> {name}',
    description:
      'Metric row name of a graded classification metric. <group> wraps the metric group, shown in grey; {name} is the metric name as the evaluation service reports it, in English.',
  },
  rowClassificationMetric: {
    id: 'testStudio.results.breakdown.row.classificationMetric',
    defaultMessage: '<group>Classification:</group> {name}',
    description:
      'Metric row name. <group> wraps the metric group, shown in grey; {name} is the metric name as the evaluation service reports it, in English.',
  },
  ecarbValue: {
    id: 'testStudio.results.breakdown.ecarbValue',
    defaultMessage: '{percent} ({gain}x)',
    description:
      'Value of the ECARB@30 metric. {percent} is the formatted share of errors caught; {gain} is the formatted gain over random review, followed by x (times).',
  },
  notAvailable: {
    id: 'testStudio.results.notAvailable',
    defaultMessage: 'N/A',
    description: 'Shown in place of a metric or cost value the test run does not have.',
  },
  fieldMetricsEmpty: {
    id: 'testStudio.results.fieldMetrics.empty',
    defaultMessage: 'No field metrics found',
    description: 'Shown in the field metrics table when the run has no field metrics.',
  },
  fieldMetricsNoMatch: {
    id: 'testStudio.results.fieldMetrics.noMatch',
    defaultMessage: 'No fields match the filter',
    description: 'Shown in the field metrics table when no field matches the search text.',
  },
  colFieldName: {
    id: 'testStudio.results.fieldMetrics.column.fieldName',
    defaultMessage: 'Field Name',
    description: 'Column header in the field metrics table.',
  },
  colAccuracy: {
    id: 'testStudio.results.fieldMetrics.column.accuracy',
    defaultMessage: 'Accuracy',
    description: 'Column header: the accuracy of one field.',
  },
  colObservations: {
    id: 'testStudio.results.fieldMetrics.column.observations',
    defaultMessage: 'Observations',
    description: 'Column header: how many values of the field were compared with the ground truth.',
  },
  colMargin: {
    id: 'testStudio.results.fieldMetrics.column.margin',
    defaultMessage: '95% margin',
    description: 'Column header: the margin of error of the field accuracy at 95% confidence.',
  },
  colPrecision: {
    id: 'testStudio.results.fieldMetrics.column.precision',
    defaultMessage: 'Precision',
    description: 'Column header: the precision metric of one field.',
  },
  colRecall: {
    id: 'testStudio.results.fieldMetrics.column.recall',
    defaultMessage: 'Recall',
    description: 'Column header: the recall metric of one field.',
  },
  colBrier: {
    id: 'testStudio.results.fieldMetrics.column.brier',
    defaultMessage: 'Brier',
    description: 'Column header: the Brier score of one field; Brier is a person’s name.',
  },
  confidenceInterval: {
    id: 'testStudio.results.fieldMetrics.confidenceInterval',
    defaultMessage: '95% confidence interval: {bounds}',
    description: 'First line of the popover on a field accuracy margin. {bounds} is the formatted interval, such as 0.812 – 0.934.',
  },
  intervalNote: {
    id: 'testStudio.results.fieldMetrics.intervalNote',
    defaultMessage:
      '{count, plural, one {Measured on # observation.} other {Measured on # observations.}} Sampling uncertainty only — it does not account for errors in the ground truth itself, or for observations that repeat within one document.',
    description: 'Second line of the popover on a field accuracy margin. {count} is the number of observations the margin was measured on.',
  },
  marginLowEvidence: {
    id: 'testStudio.results.fieldMetrics.marginLowEvidence',
    defaultMessage: '{margin} (low n)',
    description:
      'A margin of error measured on few observations. {margin} is the formatted margin, such as ±12.4; n is the statistical symbol for the number of observations.',
  },
  fieldMetricsHeader: {
    id: 'testStudio.results.fieldMetrics.header',
    defaultMessage: 'Field Level Metrics',
    description: 'Heading of the per-field metrics table of a test run.',
  },
  viewDetails: {
    id: 'testStudio.results.fieldMetrics.viewDetails',
    defaultMessage: 'View Details',
    description: 'Header of the collapsible section holding the field metrics table.',
  },
  filterAriaLabel: {
    id: 'testStudio.results.fieldMetrics.filterAriaLabel',
    defaultMessage: 'Filter field metrics',
    description: 'Accessible label of the search box over the field metrics table.',
  },
  filterPlaceholder: {
    id: 'testStudio.results.fieldMetrics.filterPlaceholder',
    defaultMessage: 'Search fields...',
    description: 'Placeholder of the search box over the field metrics table.',
  },
  collapseAll: {
    id: 'testStudio.results.fieldMetrics.collapseAll',
    defaultMessage: 'Collapse all',
    description: 'Accessible label of the button that collapses every nested field row.',
  },
  expandAll: {
    id: 'testStudio.results.fieldMetrics.expandAll',
    defaultMessage: 'Expand all',
    description: 'Accessible label of the button that expands every nested field row.',
  },
  preferencesTitle: {
    id: 'testStudio.results.fieldMetrics.preferences.title',
    defaultMessage: 'Preferences',
    description: 'Title of the field metrics table preferences dialog.',
  },
  preferencesConfirm: {
    id: 'testStudio.results.fieldMetrics.preferences.confirm',
    defaultMessage: 'Confirm',
    description: 'Button that applies the field metrics table preferences.',
  },
  preferencesCancel: {
    id: 'testStudio.results.fieldMetrics.preferences.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the field metrics table preferences without applying them.',
  },
  pageSize: {
    id: 'testStudio.results.fieldMetrics.preferences.pageSize',
    defaultMessage: 'Page size',
    description: 'Title of the page size choice in the field metrics table preferences.',
  },
  pageSizeOption: {
    id: 'testStudio.results.fieldMetrics.preferences.pageSizeOption',
    defaultMessage: '{count, plural, one {# field} other {# fields}}',
    description: 'A page size choice in the field metrics table preferences. {count} is the number of fields per page.',
  },
  visibleColumns: {
    id: 'testStudio.results.fieldMetrics.preferences.visibleColumns',
    defaultMessage: 'Visible columns',
    description: 'Title of the column choice in the field metrics table preferences.',
  },
  fieldMetricsColumns: {
    id: 'testStudio.results.fieldMetrics.preferences.columnGroup',
    defaultMessage: 'Field metrics columns',
    description: 'Label of the group of columns in the field metrics table preferences.',
  },
  prefAuroc: {
    id: 'testStudio.results.fieldMetrics.preferences.auroc',
    defaultMessage: 'AUROC (Confidence)',
    description: 'Column choice in the field metrics table preferences; AUROC is an acronym of a confidence metric.',
  },
  prefEcarb: {
    id: 'testStudio.results.fieldMetrics.preferences.ecarb30',
    defaultMessage: 'ECARB@30 (Review Budget)',
    description:
      'Column choice in the field metrics table preferences; ECARB@30 is the name of a metric (errors caught at a 30% review budget).',
  },
  prefEce: {
    id: 'testStudio.results.fieldMetrics.preferences.ece',
    defaultMessage: 'ECE (Calibration)',
    description: 'Column choice in the field metrics table preferences; ECE is the acronym of expected calibration error.',
  },
  prefBrier: {
    id: 'testStudio.results.fieldMetrics.preferences.brier',
    defaultMessage: 'Brier Score',
    description: 'Column choice in the field metrics table preferences; Brier is a person’s name.',
  },
  costHeader: {
    id: 'testStudio.results.cost.header',
    defaultMessage: 'Estimated Cost',
    description: 'Heading of the estimated cost table of a test run.',
  },
  costSubtotal: {
    id: 'testStudio.results.cost.subtotal',
    defaultMessage: '{context} Subtotal',
    description:
      'Subtotal row of the estimated cost table. {context} is the processing step the costs belong to, such as OCR, as the service reports it.',
  },
  costTotal: {
    id: 'testStudio.results.cost.total',
    defaultMessage: 'Total',
    description: 'Total row of the estimated cost table.',
  },
  costContext: {
    id: 'testStudio.results.cost.column.context',
    defaultMessage: 'Context',
    description: 'Column header of the estimated cost table: the processing step a cost belongs to.',
  },
  costServiceApi: {
    id: 'testStudio.results.cost.column.serviceApi',
    defaultMessage: 'Service/Api',
    description: 'Column header of the estimated cost table: the AWS service and API that was charged.',
  },
  costUnit: {
    id: 'testStudio.results.cost.column.unit',
    defaultMessage: 'Unit',
    description: 'Column header of the estimated cost table: the unit charged for.',
  },
  costValue: {
    id: 'testStudio.results.cost.column.value',
    defaultMessage: 'Value',
    description: 'Column header of the estimated cost table: how many units were used.',
  },
  costUnitCost: {
    id: 'testStudio.results.cost.column.unitCost',
    defaultMessage: 'Unit Cost',
    description: 'Column header of the estimated cost table.',
  },
  costEstimated: {
    id: 'testStudio.results.cost.column.estimatedCost',
    defaultMessage: 'Estimated Cost',
    description: 'Column header of the estimated cost table.',
  },
  unknownError: {
    id: 'testStudio.results.unknownError',
    defaultMessage: 'Unknown error',
    description: 'Shown on a test run results page when loading the results failed without a message.',
  },
  loading: {
    id: 'testStudio.results.loading',
    defaultMessage: 'Loading test results...',
    description: 'Progress label while a test run’s results load.',
  },
  title: {
    id: 'testStudio.results.title',
    defaultMessage: 'Test Results: {runId}',
    description: 'Heading of a test run results page. {runId} is the test run ID.',
  },
  titleWithTestSet: {
    id: 'testStudio.results.titleWithTestSet',
    defaultMessage: 'Test Results: {runId} ({testSetName})',
    description: 'Heading of a test run results page. {runId} is the test run ID; {testSetName} is the name of the test set it ran.',
  },
  backToResults: {
    id: 'testStudio.results.backToResults',
    defaultMessage: 'Back to Test Results',
    description: 'Button that returns from a test run results page to the list of test runs.',
  },
  noResults: {
    id: 'testStudio.results.noResults',
    defaultMessage: 'No test results found',
    description: 'Shown on a test run results page when the service returned no results for the run.',
  },
  reRunButton: {
    id: 'testStudio.results.reRun.button',
    defaultMessage: 'Re-Run',
    description: 'Header button that opens the dialog to run the same test set again.',
  },
  configButton: {
    id: 'testStudio.results.configButton',
    defaultMessage: 'Config',
    description: 'Header button that exports the configuration the test run used.',
  },
  context: {
    id: 'testStudio.results.context',
    defaultMessage: 'Context: {context}',
    description: 'Line under the heading. {context} is the free text the user entered when starting the run.',
  },
  filesProcessed: {
    id: 'testStudio.results.filesProcessed',
    defaultMessage: '{completed}/{total} files processed',
    description:
      'Progress next to the run status. {completed} is the number of files processed; {total} is the number of files in the run.',
  },
  availableHeader: {
    id: 'testStudio.results.available.header',
    defaultMessage: 'Test Results Available',
    description: 'Header of a success notice shown when the run has accuracy metrics.',
  },
  availableBody: {
    id: 'testStudio.results.available.body',
    defaultMessage: 'Test run completed with accuracy and performance metrics',
    description: 'Body of the success notice shown when the run has accuracy metrics.',
  },
  draftHeader: {
    id: 'testStudio.results.draftLabeling.header',
    defaultMessage: 'No accuracy metrics — this run produced labels rather than being scored',
    description: 'Header of a notice on a completed draft-labeling run, which creates ground truth labels and so is never scored.',
  },
  draftBody: {
    id: 'testStudio.results.draftLabeling.body',
    defaultMessage:
      'A draft-labeling run creates the ground truth, so there is nothing to score it against. Review the drafts in the test set, then run a test against the published version to get accuracy metrics.',
    description: 'Body of the notice on a completed draft-labeling run.',
  },
  evaluationDisabledHeader: {
    id: 'testStudio.results.evaluationDisabled.header',
    defaultMessage: 'No accuracy metrics — evaluation is turned off in this configuration',
    description: 'Header of a notice on a completed run whose configuration had evaluation turned off.',
  },
  evaluationDisabledBody: {
    id: 'testStudio.results.evaluationDisabled.body',
    defaultMessage:
      "This run was processed with <code>evaluation.enabled</code> set to false, so its documents were never scored against the test set's ground truth. Turn evaluation on in the configuration profile and run the test set again to get accuracy metrics.",
    description:
      'Body of the notice on a run whose configuration had evaluation turned off. <code> wraps the configuration setting name evaluation.enabled, shown as code, which stays as it is; false is its value and stays as it is too.',
  },
  noAccuracyHeader: {
    id: 'testStudio.results.noAccuracy.header',
    defaultMessage: 'No Accuracy Data',
    description: 'Header of a warning on a completed run that has no accuracy metrics.',
  },
  noAccuracyBody: {
    id: 'testStudio.results.noAccuracy.body',
    defaultMessage:
      'Test run completed but accuracy metrics are not available. This usually means the test set had no published ground truth to score against.',
    description: 'Body of the warning on a completed run that has no accuracy metrics.',
  },
  kpiTotalCost: {
    id: 'testStudio.results.kpi.totalCost',
    defaultMessage: 'Total Cost',
    description: 'Key metric label: the total cost of the run.',
  },
  kpiAvgCostPerPage: {
    id: 'testStudio.results.kpi.avgCostPerPage',
    defaultMessage: 'Avg Cost/Page',
    description: 'Key metric label: the average cost per page.',
  },
  kpiAvgConfidence: {
    id: 'testStudio.results.kpi.avgConfidence',
    defaultMessage: 'Avg Confidence',
    description: 'Key metric label: the average confidence score.',
  },
  kpiAvgAccuracy: {
    id: 'testStudio.results.kpi.avgAccuracy',
    defaultMessage: 'Avg Accuracy',
    description: 'Key metric label: the average accuracy.',
  },
  kpiAvgWeightedScore: {
    id: 'testStudio.results.kpi.avgWeightedScore',
    defaultMessage: 'Avg Weighted Score',
    description: 'Key metric label: the average weighted overall score.',
  },
  kpiExcludedDocs: {
    id: 'testStudio.results.kpi.excludedDocs',
    defaultMessage: 'Excluded Docs',
    description: 'Key metric label: documents left out of scoring because their class has nothing to extract.',
  },
  kpiDuration: {
    id: 'testStudio.results.kpi.duration',
    defaultMessage: 'Duration',
    description: 'Key metric label: how long the run took.',
  },
  kpiConfigProfile: {
    id: 'testStudio.results.kpi.configProfile',
    defaultMessage: 'Config Profile',
    description: 'Key metric label: the configuration profile the run used.',
  },
  durationMinutes: {
    id: 'testStudio.results.kpi.durationMinutes',
    defaultMessage: '{minutes}m {seconds}s',
    description: 'A run duration of a minute or more. m is the abbreviation of minutes and s of seconds.',
  },
  durationSeconds: {
    id: 'testStudio.results.kpi.durationSeconds',
    defaultMessage: '{seconds}s',
    description: 'A run duration of less than a minute. s is the abbreviation of seconds.',
  },
  barChart: {
    id: 'testStudio.results.chart.bar',
    defaultMessage: 'Bar Chart',
    description: 'Chart type choice for the score distribution.',
  },
  lineChart: {
    id: 'testStudio.results.chart.line',
    defaultMessage: 'Line Chart',
    description: 'Chart type choice for the score distribution.',
  },
  selectChartType: {
    id: 'testStudio.results.chart.selectType',
    defaultMessage: 'Select chart type',
    description: 'Placeholder of the chart type choice for the score distribution.',
  },
  chartDocuments: {
    id: 'testStudio.results.chart.documents',
    defaultMessage: '{total, plural, one {# document} other {# documents}}',
    description: 'Subtitle of the score distribution chart when no document was excluded. {total} is the number of documents.',
  },
  chartDocumentsWithExcluded: {
    id: 'testStudio.results.chart.documentsWithExcluded',
    defaultMessage: '{total, plural, one {# document} other {# documents}} · {scored, number} scored · {excluded, number} excluded',
    description:
      'Subtitle of the score distribution chart. {total} is the number of documents, {scored} how many were scored and {excluded} how many were left out of scoring.',
  },
  chartHeader: {
    id: 'testStudio.results.chart.header',
    defaultMessage: 'Weighted Overall Score Distribution ({runId})',
    description: 'Heading of the chart of how the documents’ weighted overall scores are distributed. {runId} is the test run ID.',
  },
  chartTooltipRange: {
    id: 'testStudio.results.chart.tooltip.range',
    defaultMessage: '{count, plural, one {# document in range {range}} other {# documents in range {range}}}',
    description: 'First line of a chart bar’s description. {count} is the number of documents; {range} is a score range such as 0.8-0.9.',
  },
  chartTooltipDoc: {
    id: 'testStudio.results.chart.tooltip.document',
    defaultMessage: '• {docId} ({score})',
    description: 'A document line of a chart bar’s description. {docId} is the document ID; {score} is its formatted score.',
  },
  chartTooltipMore: {
    id: 'testStudio.results.chart.tooltip.more',
    defaultMessage: '...and {count, plural, one {# more document} other {# more documents}}',
    description: 'Last line of a chart bar’s description. {count} is the number of documents not listed.',
  },
  chartXAxis: {
    id: 'testStudio.results.chart.xAxis',
    defaultMessage: 'Weighted Overall Score Range',
    description: 'Horizontal axis label of the score distribution chart.',
  },
  chartYAxis: {
    id: 'testStudio.results.chart.yAxis',
    defaultMessage: 'Number of Documents',
    description: 'Vertical axis label of the score distribution chart, and the series name in its tooltip.',
  },
  chartScoreRange: {
    id: 'testStudio.results.chart.scoreRange',
    defaultMessage: 'Score Range: {range}',
    description: 'Tooltip title of a chart point. {range} is a score range such as 0.8-0.9.',
  },
  selectCount: {
    id: 'testStudio.results.lowest.selectCount',
    defaultMessage: 'Select count',
    description: 'Placeholder of the choice of how many lowest-scoring documents to list.',
  },
  lowestHeader: {
    id: 'testStudio.results.lowest.header',
    defaultMessage: 'Documents with Lowest Weighted Overall Scores',
    description: 'Heading of the table of the documents with the lowest scores.',
  },
  colDocumentId: {
    id: 'testStudio.results.column.documentId',
    defaultMessage: 'Document ID',
    description: 'Column header: the document ID.',
  },
  colWeightedOverallScore: {
    id: 'testStudio.results.column.weightedOverallScore',
    defaultMessage: 'Weighted Overall Score',
    description: 'Column header: a document’s weighted overall score.',
  },
  colScore: {
    id: 'testStudio.results.column.score',
    defaultMessage: 'Score',
    description: 'Column header: a document’s score.',
  },
  reRunHeader: {
    id: 'testStudio.results.reRun.header',
    defaultMessage: 'Re-Run Test',
    description: 'Title of the dialog that runs the same test set again.',
  },
  reRunCancel: {
    id: 'testStudio.results.reRun.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the Re-Run Test dialog without starting a run.',
  },
  reRunSubmit: {
    id: 'testStudio.results.reRun.submit',
    defaultMessage: 'Re-Run Test',
    description: 'Button in the Re-Run Test dialog that starts the run.',
  },
  reRunTestSet: {
    id: 'testStudio.results.reRun.testSet',
    defaultMessage: '<strong>Test Set:</strong> {name}',
    description: 'Line in the Re-Run Test dialog. {name} is the test set name.',
  },
  reRunPattern: {
    id: 'testStudio.results.reRun.pattern',
    defaultMessage: '<strong>Pattern:</strong> {pattern}',
    description:
      'Line in the Re-Run Test dialog. {pattern} is the file name pattern the test set was built from (such as *.pdf), or a note saying why there is none. A file name pattern, not a processing pattern.',
  },
  reRunFiles: {
    id: 'testStudio.results.reRun.files',
    defaultMessage: '<strong>Files:</strong> {files}',
    description: 'Line in the Re-Run Test dialog. {files} is the number of files in the test set, or a note saying why it is not known.',
  },
  testSetNotFound: {
    id: 'testStudio.results.reRun.testSetNotFound',
    defaultMessage: 'Test set not found',
    description: 'Re-Run Test dialog: shown as the pattern when the test set no longer exists.',
  },
  uploadedFiles: {
    id: 'testStudio.results.reRun.uploadedFiles',
    defaultMessage: 'Uploaded files',
    description: 'Re-Run Test dialog: shown as the pattern of a test set built from uploaded files.',
  },
  testSetDeleted: {
    id: 'testStudio.results.reRun.testSetDeleted',
    defaultMessage: 'Test set deleted',
    description: 'Re-Run Test dialog: shown as the file count when the test set no longer exists.',
  },
  fileCount: {
    id: 'testStudio.results.reRun.fileCount',
    defaultMessage: '{count, plural, one {# file} other {# files}}',
    description: 'Re-Run Test dialog: the number of files in the test set.',
  },
  loadingShort: {
    id: 'testStudio.results.reRun.loading',
    defaultMessage: 'Loading...',
    description: 'Re-Run Test dialog: shown as the file count while the test set loads.',
  },
  numberOfFiles: {
    id: 'testStudio.results.reRun.numberOfFiles',
    defaultMessage: 'Number of Files',
    description: 'Label of the field in the Re-Run Test dialog that limits how many files are processed.',
  },
  numberOfFilesHintMax: {
    id: 'testStudio.results.reRun.numberOfFilesHintMax',
    defaultMessage: 'Optional: Limit the number of files to process (max: {max})',
    description: 'Description of the Number of Files field. {max} is the number of files in the test set.',
  },
  numberOfFilesHint: {
    id: 'testStudio.results.reRun.numberOfFilesHint',
    defaultMessage: 'Optional: Limit the number of files to process.',
    description: 'Description of the Number of Files field when the test set size is not known.',
  },
  numberOfFilesPlaceholder: {
    id: 'testStudio.results.reRun.numberOfFilesPlaceholder',
    defaultMessage: 'Enter 1-{max}',
    description: 'Placeholder of the Number of Files field. {max} is the number of files in the test set.',
  },
  reRunContextLabel: {
    id: 'testStudio.results.reRun.context.label',
    defaultMessage: 'Context',
    description: 'Label of the free-text field in the Re-Run Test dialog that describes the run.',
  },
  reRunContextDescription: {
    id: 'testStudio.results.reRun.context.description',
    defaultMessage: 'Optional context information for this test run',
    description: 'Description of the Context field in the Re-Run Test dialog.',
  },
  reRunContextPlaceholder: {
    id: 'testStudio.results.reRun.context.placeholder',
    defaultMessage: 'Enter context information...',
    description: 'Placeholder of the Context field in the Re-Run Test dialog.',
  },
  rangeHeader: {
    id: 'testStudio.results.rangeDocuments.header',
    defaultMessage: 'Documents in Range {range}',
    description: 'Title of the dialog listing the documents of one chart bar. {range} is a score range such as 0.8-0.9.',
  },
  rangeEmpty: {
    id: 'testStudio.results.rangeDocuments.empty',
    defaultMessage: 'No documents found in this range',
    description: 'Shown in the dialog of one chart bar when it holds no documents.',
  },
  exportHeader: {
    id: 'testStudio.results.configExport.header',
    defaultMessage: 'Export Configuration',
    description: 'Title of the dialog that downloads the configuration the test run used.',
  },
  exportCancel: {
    id: 'testStudio.results.configExport.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the Export Configuration dialog.',
  },
  exportSubmit: {
    id: 'testStudio.results.configExport.submit',
    defaultMessage: 'Export',
    description: 'Button in the Export Configuration dialog that downloads the file.',
  },
  exportFormat: {
    id: 'testStudio.results.configExport.format',
    defaultMessage: 'File format',
    description: 'Label of the JSON or YAML choice in the Export Configuration dialog.',
  },
  exportFileName: {
    id: 'testStudio.results.configExport.fileName',
    defaultMessage: 'File name',
    description: 'Label of the file name field in the Export Configuration dialog.',
  },
  exportFileNamePlaceholder: {
    id: 'testStudio.results.configExport.fileNamePlaceholder',
    defaultMessage: 'configuration',
    description: 'Placeholder of the file name field in the Export Configuration dialog: an example file name, without extension.',
  },
});

/** The grey metric-group prefix of a breakdown row name ("Extraction:"). */
const metricGroup = (chunks: React.ReactNode[]): React.JSX.Element => <span style={{ color: colorTextBodySecondary }}>{chunks}</span>;
const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;
const settingCode = (chunks: React.ReactNode[]): React.JSX.Element => <Box variant="code">{chunks}</Box>;

/** Why the last Re-Run attempt started no run; `failed` carries the service's own message. */
type ReRunProblem =
  | { readonly kind: 'noTestSet' | 'invalidFileCount' | 'noRun' }
  | { readonly kind: 'tooManyFiles'; readonly max: number }
  | { readonly kind: 'failed'; readonly detail: string };

interface CostItem {
  context: string;
  serviceApi: string;
  unit: string;
  value: string;
  unitCost: string;
  estimatedCost: string;
  isTotal?: boolean;
  isSubtotal?: boolean;
  sortOrder: number;
}

interface ComprehensiveBreakdownProps {
  costBreakdown: Record<string, Record<string, Record<string, unknown>>> | null;
  accuracyBreakdown: Record<string, number> | null;
  splitClassificationMetrics: Record<string, unknown> | null;
  gradedPacketMetrics: GradedPacketMetrics | null;
  fieldMetrics: Record<string, unknown> | null;
  averageWeightedScore: number | null;
  confidenceMetrics: unknown;
}

const ComprehensiveBreakdown = ({
  costBreakdown,
  accuracyBreakdown: reportedAccuracyBreakdown,
  splitClassificationMetrics: reportedSplitMetrics,
  gradedPacketMetrics,
  fieldMetrics,
  averageWeightedScore,
  confidenceMetrics,
}: ComprehensiveBreakdownProps): React.JSX.Element => {
  const { formatFixed, formatNumber, formatPercent, locale } = useFormatters();
  const intl = useIntl();
  const notAvailable = intl.formatMessage(messages.notAvailable);
  // A run that scored nothing reports these metrics as nulls, which are not
  // shown as a table of zeros (see metricValue.ts).
  const accuracyBreakdown = withMeasuredValues(reportedAccuracyBreakdown);
  const splitClassificationMetrics = withMeasuredValues(reportedSplitMetrics, isSplitRateKey);
  const fixed3 = (value: number): string => formatFixed(value, 3);
  const hasGradedPacketMetrics = !!gradedPacketMetrics?.mean && Object.keys(gradedPacketMetrics.mean).length > 0;

  if (!costBreakdown && !accuracyBreakdown && !splitClassificationMetrics && !hasGradedPacketMetrics && !fieldMetrics) {
    return <Box>{intl.formatMessage(messages.noBreakdown)}</Box>;
  }

  return (
    <SpaceBetween direction="vertical" size="l">
      {/* Combined Accuracy and Split Classification Metrics */}
      {(accuracyBreakdown || splitClassificationMetrics || hasGradedPacketMetrics) && (
        <Container header={<Header variant="h3">{intl.formatMessage(messages.breakdownHeader)}</Header>}>
          <SpaceBetween direction="vertical" size="m">
            {/* Main metrics */}
            <Table
              resizableColumns
              items={(() => {
                const mainItems = [];

                // Add Weighted Overall Score
                if (averageWeightedScore !== null) {
                  mainItems.push({
                    metric: (
                      <>
                        <FormattedMessage {...messages.rowWeightedOverallScore} values={{ group: metricGroup }} />
                        <MetricInfo metric="Avg Weighted Score" />
                      </>
                    ),
                    value: formatFixed(averageWeightedScore, 3),
                  });
                }

                // Add Page and Split with Order Accuracy
                if (splitClassificationMetrics) {
                  if (splitClassificationMetrics.page_level_accuracy !== undefined) {
                    mainItems.push({
                      metric: (
                        <>
                          <FormattedMessage {...messages.rowPageLevelAccuracy} values={{ group: metricGroup }} />
                          <MetricInfo metric="Page Level Accuracy" />
                        </>
                      ),
                      value: metricText(splitClassificationMetrics.page_level_accuracy, fixed3, intl),
                    });
                  }

                  if (splitClassificationMetrics.split_accuracy_with_order !== undefined) {
                    mainItems.push({
                      metric: (
                        <>
                          <FormattedMessage {...messages.rowSplitAccuracyWithOrder} values={{ group: metricGroup }} />
                          <MetricInfo metric="Split Accuracy With Order" />
                        </>
                      ),
                      value: metricText(splitClassificationMetrics.split_accuracy_with_order, fixed3, intl),
                    });
                  }
                }

                return mainItems;
              })()}
              columnDefinitions={[
                { id: 'metric', header: intl.formatMessage(messages.metricColumn), cell: (item) => item.metric, width: 410 },
                { id: 'value', header: intl.formatMessage(messages.valueColumn), cell: (item) => item.value, width: 200 },
              ]}
              variant="embedded"
            />

            {/* Details in collapsible section */}
            <ExpandableSection headerText={intl.formatMessage(messages.additionalMetrics)}>
              <Container>
                <Table
                  resizableColumns
                  items={[
                    // All accuracy breakdown metrics
                    ...(accuracyBreakdown
                      ? Object.entries(accuracyBreakdown).map(([key, value]) => {
                          const displayName = key.replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase());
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
                          const metricKey = extendedMetricMap[key];

                          return {
                            metric: (
                              <>
                                <FormattedMessage {...messages.rowExtractionMetric} values={{ group: metricGroup, name: displayName }} />
                                {metricKey && <MetricInfo metric={metricKey} />}
                              </>
                            ),
                            value: metricText(value, fixed3, intl),
                          };
                        })
                      : []),
                    // Confidence calibration metrics (Stickler v0.4.0+)
                    ...(() => {
                      const confMetrics = parseConfidenceMetrics(confidenceMetrics);
                      if (!confMetrics) return [];

                      const items = [];
                      const { overall, coverage } = confMetrics;

                      if (overall) {
                        if (overall.auroc?.value !== null && overall.auroc?.value !== undefined) {
                          items.push({
                            metric: (
                              <>
                                <FormattedMessage {...messages.rowAuroc} values={{ group: metricGroup }} />
                                <MetricInfo metric="AUROC" />
                              </>
                            ),
                            value: formatFixed(overall.auroc.value, 3),
                          });
                        }
                        if (overall.ece?.value !== null && overall.ece?.value !== undefined) {
                          items.push({
                            metric: (
                              <>
                                <FormattedMessage {...messages.rowEce} values={{ group: metricGroup }} />
                                <MetricInfo metric="ECE" />
                              </>
                            ),
                            value: formatFixed(overall.ece.value, 3),
                          });
                        }
                        if (overall.brier?.value !== null && overall.brier?.value !== undefined) {
                          items.push({
                            metric: (
                              <>
                                <FormattedMessage {...messages.rowBrier} values={{ group: metricGroup }} />
                                <MetricInfo metric="Brier" />
                              </>
                            ),
                            value: formatFixed(overall.brier.value, 3),
                          });
                        }
                        // ECARB@30
                        const ecarbData = overall.error_capture_at_budget as {
                          budgets?: Record<string, { pct_errors_caught?: number; gain?: number }>;
                        };
                        const ecarb30 = ecarbData?.budgets?.['0.30'];
                        if (ecarb30?.pct_errors_caught !== null && ecarb30?.pct_errors_caught !== undefined) {
                          items.push({
                            metric: (
                              <>
                                <FormattedMessage {...messages.rowEcarb} values={{ group: metricGroup }} />
                                <MetricInfo metric="ECARB@30" />
                              </>
                            ),
                            value:
                              ecarb30.gain !== null && ecarb30.gain !== undefined
                                ? intl.formatMessage(messages.ecarbValue, {
                                    percent: formatPercent(ecarb30.pct_errors_caught, { fractionDigits: 0 }),
                                    gain: formatFixed(ecarb30.gain, 2),
                                  })
                                : notAvailable,
                          });
                        }
                      }

                      // Empty predictions, which `overall` leaves out (#2052).
                      const empty = emptyValueSummary(confMetrics);
                      if (empty) {
                        if (empty.aurocIncludingEmpty !== null) {
                          items.push({
                            metric: (
                              <>
                                <span style={{ color: colorTextBodySecondary }}>{intl.formatMessage(messages.confidencePrefix)}</span>{' '}
                                {intl.formatMessage(messages.aurocIncludingEmpty)}
                                <MetricInfo metric="AUROC_INCLUDING_EMPTY" />
                              </>
                            ),
                            value: formatFixed(empty.aurocIncludingEmpty, 3),
                          });
                        }
                        const counts =
                          empty.aurocEmptyOnly !== null
                            ? intl.formatMessage(messages.emptyPredictionsValueWithAuroc, {
                                count: empty.count,
                                wrong: empty.wrong,
                                auroc: formatFixed(empty.aurocEmptyOnly, 3),
                              })
                            : intl.formatMessage(messages.emptyPredictionsValue, { count: empty.count, wrong: empty.wrong });
                        items.push({
                          metric: (
                            <>
                              <span style={{ color: colorTextBodySecondary }}>{intl.formatMessage(messages.confidencePrefix)}</span>{' '}
                              {intl.formatMessage(messages.emptyPredictions)}
                              <MetricInfo metric="EMPTY_PREDICTIONS" />
                            </>
                          ),
                          value:
                            empty.sectionsWithoutRecord > 0
                              ? `${counts}; ${intl.formatMessage(messages.olderSectionsNotScored, { sections: empty.sectionsWithoutRecord })}`
                              : counts,
                        });
                      }

                      if (coverage) {
                        items.push({
                          metric: (
                            <>
                              <FormattedMessage {...messages.rowCoverage} values={{ group: metricGroup }} />
                              <MetricInfo metric="Coverage Ratio" />
                            </>
                          ),
                          value: `${formatPercent(coverage.ratio, { fractionDigits: 1 })} (${coverage.fields_with_confidence}/${coverage.fields_total})`,
                        });
                      }

                      return items;
                    })(),
                    // Graded packet metrics (V-measure / Rand / ordering) —
                    // R14 supplemental scores on top of the exact-match split
                    // counters above. Mean across documents that reported
                    // each key; skipped entirely when the panel has no data
                    // (older test runs or classification runs with no page
                    // overlap).
                    ...(hasGradedPacketMetrics
                      ? Object.entries(gradedPacketMetrics!.mean!).map(([key, value]) => {
                          const displayName = key.replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase());
                          return {
                            metric: (
                              <>
                                <FormattedMessage {...messages.rowGradedMetric} values={{ group: metricGroup, name: displayName }} />
                              </>
                            ),
                            value: metricText(value, fixed3, intl),
                          };
                        })
                      : []),
                    // Remaining split classification metrics
                    ...(splitClassificationMetrics
                      ? Object.entries(splitClassificationMetrics)
                          .filter(([key]) => key !== 'page_level_accuracy' && key !== 'split_accuracy_with_order')
                          .map(([key, value]) => {
                            const displayName = key.replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase());
                            // Map backend keys to MetricInfo keys
                            const mappedMetric = SPLIT_METRIC_MAP[key];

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
                              value: isSplitRateKey(key)
                                ? metricText(value, fixed3, intl)
                                : value !== null && value !== undefined
                                  ? String(value)
                                  : '0',
                            };
                          })
                      : []),
                  ]}
                  columnDefinitions={[
                    { id: 'metric', header: intl.formatMessage(messages.metricColumn), cell: (item) => item.metric, width: 410 },
                    { id: 'value', header: intl.formatMessage(messages.valueColumn), cell: (item) => item.value, width: 200 },
                  ]}
                  variant="embedded"
                />
              </Container>
            </ExpandableSection>
          </SpaceBetween>
        </Container>
      )}

      {/* Field Metrics */}
      {fieldMetrics &&
        Object.keys(fieldMetrics).length > 0 &&
        (() => {
          // Initialize with all object fields expanded
          const initialExpanded = new Set<string>();
          Object.keys(fieldMetrics).forEach((fieldName) => {
            // Check if this field has children
            if (Object.keys(fieldMetrics).some((f) => f.startsWith(fieldName + '.'))) {
              initialExpanded.add(fieldName);
            }
          });

          const [expandedFields, setExpandedFields] = React.useState<Set<string>>(initialExpanded);
          const [fieldMetricsPageSize, setFieldMetricsPageSize] = React.useState(10);
          // Parse confidence metrics to enrich field-level data
          // Backend now aggregates confidence metrics to match field_metrics structure
          const parsedConfidenceMetrics = parseConfidenceMetrics(confidenceMetrics);
          const hasConfidenceData = parsedConfidenceMetrics?.fields && Object.keys(parsedConfidenceMetrics.fields).length > 0;

          const [fieldMetricsVisibleColumns, setFieldMetricsVisibleColumns] = React.useState([
            'fieldName',
            'accuracy',
            // Directly after accuracy: a per-field accuracy measured on 3 observations
            // and one measured on 300 read identically without them.
            'observations',
            'accuracyMargin',
            'precision',
            'recall',
            ...(hasConfidenceData ? ['auroc', 'ecab30', 'ece', 'brier'] : []),
            'tp',
            'fp',
            'tn',
            'fn',
          ]);

          // Build hierarchical structure with confidence data
          const allItems = Object.entries(fieldMetrics).map(([fieldName, metrics]) => {
            const m = metrics as {
              tp?: number;
              fp?: number;
              tn?: number;
              fn?: number;
              accuracy_observations?: number;
              accuracy_margin?: number;
              accuracy_low?: number;
              accuracy_high?: number;
            };
            const tp = m.tp ?? 0;
            const fp = m.fp ?? 0;
            const tn = m.tn ?? 0;
            const fn = m.fn ?? 0;
            const total = tp + fp + tn + fn;
            const interval = accuracyIntervalForField(m);

            // Extract field-level confidence metrics (if available)
            // Backend aggregates confidence to match field_metrics keys (pattern-based)
            const fieldConfidence = parsedConfidenceMetrics?.fields?.[fieldName];
            const auroc = fieldConfidence?.auroc?.value;
            const ece = fieldConfidence?.ece?.value;
            const brier = fieldConfidence?.brier?.value;

            // Extract ECARB@30 (Error Capture at Review Budget 30%)
            const ecab = (
              fieldConfidence?.error_capture_at_budget as { budgets?: Record<string, { pct_errors_caught?: number; gain?: number }> }
            )?.budgets?.['0.30'];
            const ecabPct = ecab?.pct_errors_caught;
            const ecabGain = ecab?.gain;
            const ecabDisplay =
              ecabPct !== null && ecabPct !== undefined && ecabGain !== null && ecabGain !== undefined
                ? intl.formatMessage(messages.ecarbValue, {
                    percent: formatPercent(ecabPct, { fractionDigits: 0 }),
                    gain: formatFixed(ecabGain, 1),
                  })
                : notAvailable;

            return {
              fieldName,
              tp,
              fp,
              tn,
              fn,
              accuracy: total > 0 ? formatFixed((tp + tn) / total, 3) : notAvailable,
              observations: interval ? interval.observations : 0,
              accuracyMargin: formatMargin(interval, locale),
              // Sorting must key on the number: the displayed value is formatted, and
              // "±10.2" sorts before "±5.9" as a string. The accuracy column gets away
              // with a string because toFixed(3) is fixed-width; margins are not.
              accuracyMarginValue: interval ? interval.margin : -1,
              accuracyBounds: formatBounds(interval, locale),
              lowEvidence: isLowEvidence(interval),
              precision: tp + fp > 0 ? formatFixed(tp / (tp + fp), 3) : notAvailable,
              recall: tp + fn > 0 ? formatFixed(tp / (tp + fn), 3) : notAvailable,
              auroc: auroc !== null && auroc !== undefined ? formatFixed(auroc, 3) : notAvailable,
              ece: ece !== null && ece !== undefined ? formatFixed(ece, 3) : notAvailable,
              brier: brier !== null && brier !== undefined ? formatFixed(brier, 3) : notAvailable,
              ecab30: ecabDisplay,
              depth: (fieldName.match(/\./g) || []).length,
            };
          });

          // Check if a field has children
          const hasChildren = (fieldName: string) =>
            allItems.some((item) => item.fieldName.startsWith(fieldName + '.') && item.depth === (fieldName.match(/\./g) || []).length + 1);

          // Get parent field name
          const getParent = (fieldName: string) => {
            const parts = fieldName.split('.');
            return parts.length > 1 ? parts.slice(0, -1).join('.') : null;
          };

          // Check if field should be visible
          const isVisible = (item: { fieldName: string }) => {
            let parent = getParent(item.fieldName);
            while (parent) {
              if (!expandedFields.has(parent)) return false;
              parent = getParent(parent);
            }
            return true;
          };

          // Build display items
          const displayItems = allItems.filter(isVisible).map((item) => ({
            ...item,
            hasChildren: hasChildren(item.fieldName),
            isExpanded: expandedFields.has(item.fieldName),
          }));

          const toggleExpand = (fieldName: string) => {
            setExpandedFields((prev) => {
              const next = new Set(prev);
              if (next.has(fieldName)) {
                next.delete(fieldName);
              } else {
                next.add(fieldName);
              }
              return next;
            });
          };

          const expandAll = () => {
            const allParents = new Set<string>();
            allItems.forEach((item) => {
              if (hasChildren(item.fieldName)) allParents.add(item.fieldName);
            });
            setExpandedFields(allParents);
          };

          const collapseAll = () => {
            setExpandedFields(new Set<string>());
          };

          const allExpanded = allItems.filter((item) => hasChildren(item.fieldName)).every((item) => expandedFields.has(item.fieldName));

          const { items, collectionProps, paginationProps, filterProps } = useCollection(displayItems, {
            filtering: {
              empty: intl.formatMessage(messages.fieldMetricsEmpty),
              noMatch: intl.formatMessage(messages.fieldMetricsNoMatch),
            },
            pagination: { pageSize: fieldMetricsPageSize },
            sorting: { defaultState: { sortingColumn: { sortingField: 'fieldName' }, isDescending: false } },
          });

          const allColumnDefinitions = [
            {
              id: 'fieldName',
              header: intl.formatMessage(messages.colFieldName),
              cell: (item: (typeof displayItems)[0]) => {
                const indent = item.depth * 20;
                return (
                  <span
                    role={item.hasChildren ? 'button' : undefined}
                    tabIndex={item.hasChildren ? 0 : undefined}
                    style={{
                      cursor: item.hasChildren ? 'pointer' : 'default',
                      paddingLeft: `${indent}px`,
                      display: 'inline-flex',
                      alignItems: 'center',
                    }}
                    onClick={() => item.hasChildren && toggleExpand(item.fieldName)}
                    onKeyDown={(e) => {
                      if (item.hasChildren && (e.key === 'Enter' || e.key === ' ')) {
                        e.preventDefault();
                        toggleExpand(item.fieldName);
                      }
                    }}
                  >
                    <span style={{ display: 'inline-block', width: '16px', flexShrink: 0 }}>
                      {item.hasChildren ? (item.isExpanded ? '▼' : '▶') : ''}
                    </span>
                    {item.fieldName}
                  </span>
                );
              },
              sortingField: 'fieldName',
              minWidth: 200,
            },
            {
              id: 'accuracy',
              header: (
                <>
                  {intl.formatMessage(messages.colAccuracy)}
                  <MetricInfo metric="Accuracy" />
                </>
              ),
              cell: (item: (typeof displayItems)[0]) => item.accuracy,
              sortingField: 'accuracy',
              minWidth: 150,
            },
            {
              id: 'observations',
              header: intl.formatMessage(messages.colObservations),
              cell: (item: (typeof displayItems)[0]) => (item.observations > 0 ? item.observations : '—'),
              sortingField: 'observations',
              minWidth: 120,
            },
            {
              id: 'accuracyMargin',
              header: intl.formatMessage(messages.colMargin),
              cell: (item: (typeof displayItems)[0]) =>
                item.observations > 0 ? (
                  <Popover
                    dismissButton={false}
                    position="top"
                    size="small"
                    triggerType="text"
                    content={
                      <SpaceBetween size="xxs">
                        <Box variant="small">{intl.formatMessage(messages.confidenceInterval, { bounds: item.accuracyBounds })}</Box>
                        <Box variant="small" color="text-body-secondary">
                          {intl.formatMessage(messages.intervalNote, { count: item.observations })}
                        </Box>
                      </SpaceBetween>
                    }
                  >
                    {/* Not colour alone: a subdued margin is a real statement about
                        evidence, so it carries text too. */}
                    <Box variant="span" color={item.lowEvidence ? 'text-status-inactive' : undefined}>
                      {item.lowEvidence
                        ? intl.formatMessage(messages.marginLowEvidence, { margin: item.accuracyMargin })
                        : item.accuracyMargin}
                    </Box>
                  </Popover>
                ) : (
                  '—'
                ),
              sortingField: 'accuracyMarginValue',
              minWidth: 130,
            },
            {
              id: 'precision',
              header: (
                <>
                  {intl.formatMessage(messages.colPrecision)}
                  <MetricInfo metric="Precision" />
                </>
              ),
              cell: (item: (typeof displayItems)[0]) => item.precision,
              sortingField: 'precision',
              minWidth: 150,
            },
            {
              id: 'recall',
              header: (
                <>
                  {intl.formatMessage(messages.colRecall)}
                  <MetricInfo metric="Recall" />
                </>
              ),
              cell: (item: (typeof displayItems)[0]) => item.recall,
              sortingField: 'recall',
              minWidth: 140,
            },
            ...(hasConfidenceData
              ? [
                  {
                    id: 'auroc',
                    header: (
                      <>
                        AUROC
                        <MetricInfo metric="AUROC" />
                      </>
                    ),
                    cell: (item: (typeof displayItems)[0]) => item.auroc,
                    sortingField: 'auroc',
                    minWidth: 145,
                  },
                  {
                    id: 'ece',
                    header: (
                      <>
                        ECE
                        <MetricInfo metric="ECE" />
                      </>
                    ),
                    cell: (item: (typeof displayItems)[0]) => item.ece,
                    sortingField: 'ece',
                  },
                  {
                    id: 'brier',
                    header: (
                      <>
                        {intl.formatMessage(messages.colBrier)}
                        <MetricInfo metric="Brier" />
                      </>
                    ),
                    cell: (item: (typeof displayItems)[0]) => item.brier,
                    sortingField: 'brier',
                  },
                  {
                    id: 'ecab30',
                    header: (
                      <>
                        ECARB@30
                        <MetricInfo metric="ECARB@30" />
                      </>
                    ),
                    cell: (item: (typeof displayItems)[0]) => item.ecab30,
                    sortingField: 'ecab30',
                    minWidth: 160,
                  },
                ]
              : []),
            {
              id: 'tp',
              header: (
                <>
                  TP
                  <MetricInfo metric="TP" />
                </>
              ),
              cell: (item: (typeof displayItems)[0]) => item.tp,
              sortingField: 'tp',
            },
            {
              id: 'fp',
              header: (
                <>
                  FP
                  <MetricInfo metric="FP" />
                </>
              ),
              cell: (item: (typeof displayItems)[0]) => item.fp,
              sortingField: 'fp',
            },
            {
              id: 'tn',
              header: (
                <>
                  TN
                  <MetricInfo metric="TN" />
                </>
              ),
              cell: (item: (typeof displayItems)[0]) => item.tn,
              sortingField: 'tn',
            },
            {
              id: 'fn',
              header: (
                <>
                  FN
                  <MetricInfo metric="FN" />
                </>
              ),
              cell: (item: (typeof displayItems)[0]) => item.fn,
              sortingField: 'fn',
            },
          ];

          return (
            <Container header={<Header variant="h3">{intl.formatMessage(messages.fieldMetricsHeader)}</Header>}>
              <ExpandableSection headerText={intl.formatMessage(messages.viewDetails)} defaultExpanded={false}>
                <Table
                  {...collectionProps}
                  resizableColumns
                  visibleColumns={fieldMetricsVisibleColumns}
                  filter={
                    <TextFilter
                      filteringText={filterProps.filteringText}
                      onChange={filterProps.onChange}
                      filteringAriaLabel={intl.formatMessage(messages.filterAriaLabel)}
                      filteringPlaceholder={intl.formatMessage(messages.filterPlaceholder)}
                    />
                  }
                  items={items}
                  columnDefinitions={allColumnDefinitions}
                  pagination={
                    <SpaceBetween direction="horizontal" size="xs">
                      <Pagination
                        currentPageIndex={paginationProps.currentPageIndex}
                        pagesCount={paginationProps.pagesCount}
                        onChange={paginationProps.onChange}
                      />
                    </SpaceBetween>
                  }
                  preferences={
                    <SpaceBetween direction="horizontal" size="xs">
                      <Button
                        variant="icon"
                        iconName={allExpanded ? 'treeview-collapse' : 'treeview-expand'}
                        onClick={allExpanded ? collapseAll : expandAll}
                        ariaLabel={intl.formatMessage(allExpanded ? messages.collapseAll : messages.expandAll)}
                      />
                      <CollectionPreferences
                        title={intl.formatMessage(messages.preferencesTitle)}
                        confirmLabel={intl.formatMessage(messages.preferencesConfirm)}
                        cancelLabel={intl.formatMessage(messages.preferencesCancel)}
                        preferences={{
                          pageSize: fieldMetricsPageSize,
                          visibleContent: fieldMetricsVisibleColumns,
                        }}
                        onConfirm={({ detail }) => {
                          if (detail.pageSize) setFieldMetricsPageSize(detail.pageSize);
                          if (detail.visibleContent) setFieldMetricsVisibleColumns([...detail.visibleContent]);
                        }}
                        pageSizePreference={{
                          title: intl.formatMessage(messages.pageSize),
                          options: [10, 25, 50, 100].map((count) => ({
                            value: count,
                            label: intl.formatMessage(messages.pageSizeOption, { count }),
                          })),
                        }}
                        visibleContentPreference={{
                          title: intl.formatMessage(messages.visibleColumns),
                          options: [
                            {
                              label: intl.formatMessage(messages.fieldMetricsColumns),
                              options: [
                                { id: 'fieldName', label: intl.formatMessage(messages.colFieldName), editable: false },
                                { id: 'accuracy', label: intl.formatMessage(messages.colAccuracy) },
                                { id: 'observations', label: intl.formatMessage(messages.colObservations) },
                                { id: 'accuracyMargin', label: intl.formatMessage(messages.colMargin) },
                                { id: 'precision', label: intl.formatMessage(messages.colPrecision) },
                                { id: 'recall', label: intl.formatMessage(messages.colRecall) },
                                ...(hasConfidenceData
                                  ? [
                                      { id: 'auroc', label: intl.formatMessage(messages.prefAuroc) },
                                      { id: 'ecab30', label: intl.formatMessage(messages.prefEcarb) },
                                      { id: 'ece', label: intl.formatMessage(messages.prefEce) },
                                      { id: 'brier', label: intl.formatMessage(messages.prefBrier) },
                                    ]
                                  : []),
                                { id: 'tp', label: 'TP' },
                                { id: 'fp', label: 'FP' },
                                { id: 'tn', label: 'TN' },
                                { id: 'fn', label: 'FN' },
                              ],
                            },
                          ],
                        }}
                      />
                    </SpaceBetween>
                  }
                  variant="embedded"
                />
              </ExpandableSection>
            </Container>
          );
        })()}

      {/* Cost breakdown */}
      {costBreakdown && (
        <Container header={<Header variant="h3">{intl.formatMessage(messages.costHeader)}</Header>}>
          <Table
            resizableColumns
            wrapLines
            items={(() => {
              const costItems: CostItem[] = [];
              let totalCost = 0;
              const contextTotals: Record<string, number> = {};

              // First pass: collect all items and calculate context totals
              Object.entries(costBreakdown).forEach(([context, services]) => {
                let contextSubtotal = 0;

                Object.entries(services).forEach(([serviceUnit, details]) => {
                  // Parse service/api_unit format: find last underscore to separate unit
                  const lastUnderscoreIndex = serviceUnit.lastIndexOf('_');
                  const serviceApi = serviceUnit.substring(0, lastUnderscoreIndex);
                  const unit = serviceUnit.substring(lastUnderscoreIndex + 1);
                  const [service, ...apiParts] = serviceApi.split('/');
                  const api = apiParts.join('/');

                  const cost = (details.estimated_cost as number) || 0;
                  const unitCost = asFiniteNumber(details.unit_cost);
                  // Unpriced / not-chargeable / charged are three distinct states
                  // that must not collapse to two; costCellLabels holds that rule
                  // and its ordering, and is unit-tested in formatCost.test.ts.
                  const labels = costCellLabels(unitCost, cost, locale);
                  contextSubtotal += cost;

                  costItems.push({
                    context,
                    serviceApi: `${service}/${api}`,
                    unit: (details.unit as string) || unit,
                    value: (details.value as string) || 'N/A',
                    unitCost: labels.unitCost,
                    estimatedCost: labels.estimatedCost,
                    sortOrder: 0, // Regular items
                  });
                });

                contextTotals[context] = contextSubtotal;
                totalCost += contextSubtotal;
              });

              // Sort items by context first, then by service/api
              costItems.sort((a, b) => {
                if (a.context !== b.context) {
                  return a.context.localeCompare(b.context);
                }
                return a.serviceApi.localeCompare(b.serviceApi);
              });

              // Second pass: insert subtotal rows after each context group
              const finalItems: CostItem[] = [];
              const _currentContext: string | null = null;

              costItems.forEach((item, index) => {
                // Add the regular item
                finalItems.push(item);

                // Check if this is the last item for this context
                const nextItem = costItems[index + 1];
                const isLastInContext = !nextItem || nextItem.context !== item.context;

                if (isLastInContext) {
                  // Add subtotal row for every context
                  finalItems.push({
                    context: '',
                    serviceApi: intl.formatMessage(messages.costSubtotal, { context: item.context }),
                    unit: '',
                    value: '',
                    unitCost: '',
                    estimatedCost: formatCostUsd(contextTotals[item.context], locale),
                    isSubtotal: true,
                    sortOrder: 1, // Subtotal items
                  });
                }
              });

              // Add total row
              if (totalCost > 0) {
                finalItems.push({
                  context: '',
                  serviceApi: intl.formatMessage(messages.costTotal),
                  unit: '',
                  value: '',
                  unitCost: '',
                  estimatedCost: formatCostUsd(totalCost, locale),
                  isTotal: true,
                  sortOrder: 2, // Total item
                });
              }

              return finalItems;
            })()}
            columnDefinitions={[
              {
                id: 'context',
                header: intl.formatMessage(messages.costContext),
                cell: (item) => (item.isSubtotal || item.isTotal ? '' : item.context),
              },
              {
                id: 'serviceApi',
                header: intl.formatMessage(messages.costServiceApi),
                cell: (item) => (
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
                header: intl.formatMessage(messages.costUnit),
                cell: (item) => (item.isSubtotal || item.isTotal ? '' : item.unit),
              },
              {
                id: 'value',
                header: intl.formatMessage(messages.costValue),
                cell: (item) => {
                  if (item.isSubtotal || item.isTotal) return '';
                  const value = item.value;
                  if (value === 'N/A' || !value) return notAvailable;
                  const numValue = parseFloat(value.toString().replace(/,/g, ''));
                  return isNaN(numValue) ? value : formatNumber(numValue);
                },
              },
              {
                id: 'unitCost',
                header: intl.formatMessage(messages.costUnitCost),
                cell: (item) => (item.isSubtotal || item.isTotal ? '' : item.unitCost),
              },
              {
                id: 'estimatedCost',
                header: intl.formatMessage(messages.costEstimated),
                cell: (item) => {
                  if (item.isSubtotal || item.isTotal) {
                    return (
                      <span style={{ fontWeight: 'bold', color: item.isTotal ? colorTextLinkDefault : 'inherit' }}>
                        {item.estimatedCost}
                      </span>
                    );
                  }
                  // Already formatted when the row was built; re-running toFixed(4)
                  // here is what turned a sub-cent row back into '$0.0000'.
                  return item.estimatedCost || notAvailable;
                },
              },
            ]}
            variant="embedded"
          />
        </Container>
      )}
    </SpaceBetween>
  );
};

interface TestResultsProps {
  testRunId: string;
  setSelectedTestRunId?: ((id: string | null) => void) | null;
}

interface RangeDoc {
  docId: string;
  score: number;
}

interface SelectedRange {
  range: string;
  docs: RangeDoc[];
}

const TestResults = ({ testRunId, setSelectedTestRunId }: TestResultsProps): React.JSX.Element => {
  const intl = useIntl();
  const { addTestRun } = useAppContext();
  const { versions } = useConfigurationVersions();
  // A user who does not open the Configuration page gets profile names as text, not links to the access notice.
  const { groups } = useUserRole();
  const linkConfiguration = opensPage(CONFIGURATION_ROLES, groups);
  const { formatFixed, formatPercent, formatUsDollars } = useFormatters();
  const [results, setResults] = useState<Record<string, unknown> | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [reRunLoading, setReRunLoading] = useState(false);
  const [showReRunModal, setShowReRunModal] = useState(false);
  const [reRunContext, setReRunContext] = useState('');
  const [reRunNumberOfFiles, setReRunNumberOfFiles] = useState('');
  // Why the last Re-Run attempt started no run, shown in the Re-Run dialog.
  const [reRunProblem, setReRunProblem] = useState<ReRunProblem | null>(null);
  const [testSetFileCount, setTestSetFileCount] = useState<number | null>(null);
  const [testSetStatus, setTestSetStatus] = useState<string | null>(null);
  const [testSetFilePattern, setTestSetFilePattern] = useState<string | null>(null);
  const [chartType, setChartType] = useState<SelectProps.Option>({ value: 'bar' });
  const [showDocumentsModal, setShowDocumentsModal] = useState(false);
  const [selectedRangeData, setSelectedRangeData] = useState<SelectedRange | null>(null);
  const [lowestScoreCount, setLowestScoreCount] = useState<SelectProps.Option>({ label: '5', value: '5' });

  // Config export modal state
  const [showConfigExportModal, setShowConfigExportModal] = useState(false);
  const [configExportFormat, setConfigExportFormat] = useState('json');
  const [configExportFileName, setConfigExportFileName] = useState('');
  // The run's captured configuration, fetched when the export is opened rather
  // than with the results: getTestRun leaves it out unless asked (#2701),
  // because on a large profile it is most of the reply. Keyed by run so a
  // fetched configuration is never exported under another run's id.
  const [runConfig, setRunConfig] = useState<RunConfig | null>(null);
  const [configLoading, setConfigLoading] = useState(false);
  // Why the last attempt to open the export found nothing to export, shown on the page.
  const [configProblem, setConfigProblem] = useState<RunConfigProblem | null>(null);
  // Why the last export from the open dialog failed, shown in the dialog.
  const [exportProblem, setExportProblem] = useState<RunConfigProblem | null>(null);
  // The component is not remounted when the selected run changes, and until the
  // new run's results arrive it still shows the previous run's, with that run's
  // Config button. The reset below runs for another run and again when the shown
  // results change, and counts each time; an attempt to open the export notes the
  // count when it starts, so a fetch still in flight across a reset knows it is
  // stale and leaves the export closed. The reset clears the spinner, which is why
  // a stale fetch can return without touching it.
  const configRequest = useRef(0);
  const shownResultsRunId = results?.testRunId;
  useEffect(() => {
    configRequest.current += 1;
    setRunConfig(null);
    setConfigLoading(false);
    setConfigProblem(null);
    setExportProblem(null);
    setShowConfigExportModal(false);
  }, [testRunId, shownResultsRunId]);

  const checkTestSetStatus = async () => {
    if (!results?.testSetId) return;

    try {
      const testSetsResult = await client.graphql({
        query: getTestSets,
      });

      const testSets = testSetsResult.data.getTestSets || [];
      const testSet = testSets.find((ts) => ts?.id === results.testSetId);

      if (testSet) {
        setTestSetStatus(testSet.status ?? null);
        setTestSetFileCount(testSet.fileCount ?? null);
        setTestSetFilePattern(testSet.filePattern ?? null);
      } else {
        setTestSetStatus('NOT_FOUND');
        setTestSetFileCount(0);
        setTestSetFilePattern(null);
      }
    } catch (err) {
      console.error('Failed to check test set status:', err);
      setTestSetStatus('ERROR');
      setTestSetFileCount(0);
    }
  };

  useEffect(() => {
    let isCancelled = false;

    const fetchResults = async () => {
      if (isCancelled) return;

      try {
        const result = await client.graphql({
          query: getTestRun,
          variables: { testRunId },
        });

        if (isCancelled) return;

        const testRun = result.data.getTestRun;
        console.log('Test results:', testRun);
        setResults(testRun as Record<string, unknown> | null);
      } catch (err) {
        if (!isCancelled) {
          const typedErr = err as { errors?: Array<{ message: string }> };
          const errorMsg = typedErr.errors?.[0]?.message || (err as Error).message || intl.formatMessage(messages.unknownError);
          setError(errorMsg);
        }
      } finally {
        if (!isCancelled) {
          setLoading(false);
        }
      }
    };

    fetchResults();

    return () => {
      isCancelled = true;
    };
  }, [testRunId]);

  useEffect(() => {
    if (results?.testSetId) {
      checkTestSetStatus();
    }
  }, [results]);

  if (loading) return <ProgressBar status="in-progress" label={intl.formatMessage(messages.loading)} />;

  if (error) {
    const handleBackClick = () => {
      if (setSelectedTestRunId) {
        setSelectedTestRunId(null);
      } else {
        window.location.replace('#/test-studio?tab=executions');
      }
    };

    // Determine if this is a processing state or actual error
    const isProcessing =
      error.includes('evaluating results') || error.includes('not complete') || error.includes('QUEUED') || error.includes('RUNNING');

    return (
      <Container header={<Header variant="h1">{intl.formatMessage(messages.title, { runId: testRunId })}</Header>}>
        <SpaceBetween size="m">
          <Alert type={isProcessing ? 'info' : 'error'}>{error}</Alert>
          <Button onClick={handleBackClick}>{intl.formatMessage(messages.backToResults)}</Button>
        </SpaceBetween>
      </Container>
    );
  }

  if (!results) {
    const handleBackClick = () => {
      if (setSelectedTestRunId) {
        setSelectedTestRunId(null);
      } else {
        window.location.replace('#/test-studio?tab=executions');
      }
    };

    return (
      <Container
        header={<TestStudioHeader title={intl.formatMessage(messages.title, { runId: testRunId })} onBackClick={handleBackClick} />}
      >
        <Box>{intl.formatMessage(messages.noResults)}</Box>
      </Container>
    );
  }

  const getStatusColor = (status: string): string => {
    if (status === 'COMPLETE') return 'green';
    if (status === 'RUNNING') return 'blue';
    return 'red';
  };

  const hasAccuracyData = results.overallAccuracy !== null && results.overallAccuracy !== undefined;
  const notAvailable = intl.formatMessage(messages.notAvailable);
  // Labels are formatted at render so a language change relabels the chosen chart type too.
  const chartTypeOptions: SelectProps.Option[] = [
    { label: intl.formatMessage(messages.barChart), value: 'bar' },
    { label: intl.formatMessage(messages.lineChart), value: 'line' },
  ];

  // How many documents have a usable weighted score. The two score panels key on
  // this rather than on ``weightedOverallScores`` itself, which arrives as an
  // AWSJSON string: the string ``"{}"`` of a run whose scores were not stored
  // (#2687) is truthy and ``Object.keys`` of it has length 2, so both panels
  // rendered empty for such a run, and would now do so beneath the notice saying
  // they are not available.
  const scoredDocumentCount = results.weightedOverallScores
    ? Object.keys(parseWeightedOverallScoresFinite(results.weightedOverallScores as string)).length
    : 0;

  // Average weighted overall score: the resolver's mean, or the mean of the finite
  // per-document scores when the response has none (see averageWeightedScoreOf).
  const averageWeightedScore = averageWeightedScoreOf(results);

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const costBreakdown: any = results.costBreakdown ? parseCostBreakdown(results.costBreakdown as string) : null;

  // Calculate avg cost per page from costBreakdown page counts
  const avgCostPerPage = calculateAvgCostPerPage(results.totalCost as number, costBreakdown);
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const accuracyBreakdown: any = results.accuracyBreakdown ? parseAccuracyBreakdown(results.accuracyBreakdown as string) : null;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const splitClassificationMetrics: any = results.splitClassificationMetrics
    ? parseSplitClassificationMetrics(results.splitClassificationMetrics as string)
    : null;
  // Graded packet metrics (R14). Parse yields ``{}`` for absent/empty
  // payloads; treat that as null so the panel's presence check works with
  // ``||`` like the sibling metrics.
  const parsedGradedPacketMetrics = results.gradedPacketMetrics ? parseGradedPacketMetrics(results.gradedPacketMetrics as string) : null;
  const gradedPacketMetrics =
    parsedGradedPacketMetrics && parsedGradedPacketMetrics.mean && Object.keys(parsedGradedPacketMetrics.mean).length > 0
      ? parsedGradedPacketMetrics
      : null;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const fieldMetrics: any = results.fieldMetrics ? parseFieldMetrics(results.fieldMetrics as string) : null;
  // Per-section classification mismatches. Absent on runs aggregated before this
  // shipped and on the Athena fallback path when the aggregation Lambda supplied
  // none, both of which parse to {} — the panel renders nothing rather than an
  // empty table in that case.
  const classificationErrors = results.classificationErrors ? parseClassificationErrors(results.classificationErrors as string) : null;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const _confusionMatrix: any = results.confusionMatrix ? parseConfusionMatrix(results.confusionMatrix as string) : null;

  // Helper function to get the merged config from the fetched run configuration
  // The config may be stored as a JSON string (possibly double-stringified) with {Default: {...}, Custom: {...}} or already merged
  const getMergedConfig = (config: unknown): Record<string, unknown> | null => {
    if (!config) return null;

    // Parse if it's a string (may be double-stringified) using typed parser
    let parsedConfig: Record<string, unknown> | null =
      typeof config === 'string' ? parseTestRunConfig(config) : (config as Record<string, unknown>);
    if (!parsedConfig) return null;

    // If config is wrapped in a "Config" object, extract it
    if (parsedConfig.Config && typeof parsedConfig.Config === 'object') {
      parsedConfig = parsedConfig.Config as Record<string, unknown>;
    }

    // Deep merge helper function
    const deepMerge = (target: Record<string, unknown>, source: Record<string, unknown>): Record<string, unknown> => {
      const output = { ...target };
      if (source && typeof source === 'object' && !Array.isArray(source)) {
        Object.keys(source).forEach((key) => {
          if (source[key] && typeof source[key] === 'object' && !Array.isArray(source[key])) {
            if (target[key] && typeof target[key] === 'object' && !Array.isArray(target[key])) {
              output[key] = deepMerge(target[key] as Record<string, unknown>, source[key] as Record<string, unknown>);
            } else {
              output[key] = { ...(source[key] as Record<string, unknown>) };
            }
          } else {
            output[key] = source[key];
          }
        });
      }
      return output;
    };

    // If config has Default and Custom properties, merge them
    const parsed = parsedConfig as Record<string, unknown>;
    if (parsed && parsed.Default && typeof parsed.Default === 'object') {
      const defaultConfig = parsed.Default as Record<string, unknown>;
      const customConfig = (parsed.Custom || {}) as Record<string, unknown>;

      console.log('Merging Default and Custom configs');
      return deepMerge(defaultConfig, customConfig);
    }

    // Config is already in merged format
    console.log('Config already in merged format or no Default/Custom found');
    return parsed as Record<string, unknown>;
  };

  // Open config export modal
  const openConfigExportModal = async () => {
    if (!results?.testRunId) return;
    const runId = results.testRunId as string;
    const request = configRequest.current;
    setConfigLoading(true);
    setConfigProblem(null);
    const loaded = await loadRunConfig(runConfig, runId, fetchRunConfig);
    // The page shows another run now: this one's configuration is not its to
    // export, and the reset that made this attempt stale has cleared the spinner.
    if (configRequest.current !== request) return;
    setConfigLoading(false);
    if (loaded.problem) {
      setRunConfig(null);
      setConfigProblem(loaded.problem);
      return;
    }
    setRunConfig(loaded.runConfig);
    setExportProblem(null);
    // Set default filename based on testRunId
    setConfigExportFileName(`test-run-${runId}-config`);
    setConfigExportFormat('json');
    setShowConfigExportModal(true);
  };

  // Handle config export
  const handleConfigExport = () => {
    try {
      const mergedConfig = getMergedConfig(configForRun(runConfig, results?.testRunId));
      if (!mergedConfig) {
        console.error('No config data available');
        setExportProblem('exportFailed');
        return;
      }

      let content;
      let mimeType;
      let fileExtension;

      if (configExportFormat === 'yaml') {
        content = yaml.dump(mergedConfig);
        mimeType = 'text/yaml';
        fileExtension = 'yaml';
      } else {
        content = JSON.stringify(mergedConfig, null, 2);
        mimeType = 'application/json';
        fileExtension = 'json';
      }

      const blob = new Blob([content], { type: mimeType });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = `${configExportFileName}.${fileExtension}`;
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
      setShowConfigExportModal(false);
    } catch (err) {
      console.error('Export failed:', err);
      setExportProblem('exportFailed');
    }
  };

  const handleReRun = async () => {
    console.log('=== handleReRun START ===');
    console.log('results.testSetId:', results?.testSetId);
    console.log('results.testSetName:', results?.testSetName);

    const testSetId = results?.testSetId;
    console.log('Using testSetId:', testSetId);

    setReRunProblem(null);
    if (!testSetId) {
      console.error('No testSetId found in results. Cannot re-run without testSetId.');
      setReRunProblem({ kind: 'noTestSet' });
      return;
    }

    // Validate numberOfFiles if provided
    if (reRunNumberOfFiles.trim()) {
      const numFiles = parseInt(reRunNumberOfFiles.trim(), 10);
      if (isNaN(numFiles) || numFiles <= 0) {
        console.error('Invalid numberOfFiles value');
        setReRunProblem({ kind: 'invalidFileCount' });
        return;
      }
      if (testSetFileCount !== null && numFiles > testSetFileCount) {
        console.error(`numberOfFiles (${numFiles}) exceeds test set file count (${testSetFileCount})`);
        setReRunProblem({ kind: 'tooManyFiles', max: testSetFileCount });
        return;
      }
    }

    setReRunLoading(true);

    try {
      // Use the generated input type rather than a hand-written structural copy:
      // a locally-declared shape stops matching whenever the schema gains a
      // field, and the mismatch surfaces as `startTestRun does not exist on
      // type {}` at the call site rather than as an error here.
      const input: TestRunInput = {
        testSetId: testSetId as string,
        ...(reRunContext && { context: reRunContext }),
        ...(reRunNumberOfFiles.trim() && { numberOfFiles: parseInt(reRunNumberOfFiles.trim(), 10) }),
      };

      console.log('About to call GraphQL with input:', input);

      const result = await client.graphql({
        query: startTestRun,
        variables: { input },
      });

      console.log('GraphQL call completed, result:', result);

      if (result?.data?.startTestRun) {
        console.log('Success! Closing modal and redirecting...');
        const newTestRun = result.data.startTestRun;
        // Add to active test runs
        addTestRun(
          newTestRun.testRunId as string,
          newTestRun.testSetName as string,
          reRunContext,
          newTestRun.filesCount as number,
          newTestRun.configVersion || '',
        );
        setShowReRunModal(false);
        setReRunContext('');
        setReRunNumberOfFiles('');
        // Navigate to test executions tab
        window.location.hash = '#/test-studio?tab=executions';
      } else {
        console.error('No startTestRun data in result');
        setReRunProblem({ kind: 'noRun' });
      }
    } catch (err) {
      console.error('GraphQL call failed:', err);
      const typedErr = err as { errors?: Array<{ message: string }> };
      if (typedErr.errors) {
        typedErr.errors.forEach((errorItem: { message: string }, index: number) => {
          console.error(`Error ${index}:`, errorItem.message);
        });
      }
      setReRunProblem({ kind: 'failed', detail: getErrorMessage(err) });
    } finally {
      setReRunLoading(false);
    }
    console.log('=== handleReRun END ===');
  };

  const reRunProblemText = (problem: ReRunProblem): string => {
    switch (problem.kind) {
      case 'failed':
        return problem.detail;
      case 'tooManyFiles':
        return intl.formatMessage(messages.reRunTooManyFiles, { max: problem.max });
      case 'noTestSet':
        return intl.formatMessage(messages.reRunNoTestSet);
      case 'invalidFileCount':
        return intl.formatMessage(messages.reRunInvalidFileCount);
      case 'noRun':
        return intl.formatMessage(messages.reRunNoRun);
    }
  };

  const reRunButton = results?.testSetId ? (
    <Button
      onClick={() => {
        setReRunProblem(null);
        setShowReRunModal(true);
      }}
      iconName="arrow-right"
      disabled={!testSetFileCount || testSetFileCount === 0}
    >
      {intl.formatMessage(messages.reRunButton)}
    </Button>
  ) : null;

  const configButton = (
    <Button onClick={() => void openConfigExportModal()} iconName="download" loading={configLoading}>
      {intl.formatMessage(messages.configButton)}
    </Button>
  );

  const contextDescription = results.context ? (
    <Box variant="p" color="text-body-secondary" margin={{ top: 'xs' }}>
      {intl.formatMessage(messages.context, { context: String(results.context) })}
    </Box>
  ) : null;

  const handleBackClick = () => {
    if (setSelectedTestRunId) {
      setSelectedTestRunId(null);
    } else {
      window.location.replace('#/test-studio?tab=executions');
    }
  };

  return (
    <Container
      header={
        <TestStudioHeader
          title={intl.formatMessage(messages.titleWithTestSet, {
            runId: String(results.testRunId),
            testSetName: String(results.testSetName),
          })}
          description={contextDescription}
          showPrintButton={true}
          additionalActions={[configButton, reRunButton].filter(Boolean)}
          onBackClick={handleBackClick}
        />
      }
    >
      <SpaceBetween direction="vertical" size="l">
        <RunConfigExportAlert problem={configProblem} onDismiss={() => setConfigProblem(null)} />

        {/* Overall Status */}
        <Box>
          <Badge color={getStatusColor(results.status as string) as 'blue' | 'green' | 'grey' | 'red'}>
            <TestRunStatusLabel status={String(results.status)} />
          </Badge>
          <Box margin={{ left: 's' }} display="inline">
            {intl.formatMessage(messages.filesProcessed, {
              completed: String(results.completedFiles),
              total: String(results.filesCount),
            })}
          </Box>
        </Box>

        {/* Test Results Alert */}
        {hasAccuracyData && (
          <Alert type="success" header={intl.formatMessage(messages.availableHeader)}>
            {intl.formatMessage(messages.availableBody)}
          </Alert>
        )}

        {/* A draft-labeling run has no baseline by construction — producing the
            labels is the point — so evaluation never runs and there are never
            accuracy metrics. Warning that they "are not available" described an
            expected outcome as a fault, on a screen already displaying "Context:
            Draft labeling run" two lines above. The server owns the rule and
            reports it as isDraftLabeling. */}
        {!hasAccuracyData && results.status === 'COMPLETE' && results.isDraftLabeling && (
          <Alert type="info" header={intl.formatMessage(messages.draftHeader)}>
            {intl.formatMessage(messages.draftBody)}
          </Alert>
        )}

        {/* Evaluation switched off in the configuration this run captured, so
            nothing was scored however much ground truth the test set has. The
            generic message below attributes missing metrics to a set with no
            published ground truth, which sends you to the test set to look for
            a problem that is not there — the setting is in the configuration
            profile. The server owns the rule and reports it as
            evaluationDisabled. */}
        {!hasAccuracyData && results.status === 'COMPLETE' && !results.isDraftLabeling && results.evaluationDisabled && (
          <Alert type="info" header={intl.formatMessage(messages.evaluationDisabledHeader)}>
            <FormattedMessage {...messages.evaluationDisabledBody} values={{ code: settingCode }} />
          </Alert>
        )}

        {!hasAccuracyData && results.status === 'COMPLETE' && !results.isDraftLabeling && !results.evaluationDisabled && (
          <Alert type="warning" header={intl.formatMessage(messages.noAccuracyHeader)}>
            {intl.formatMessage(messages.noAccuracyBody)}
          </Alert>
        )}

        {/* Detail left out of this response because of its size (too large for
            the run's record, or for the reply): the panels built from it are
            empty, and this says why (#2687). */}
        <OmittedDetailNotice omittedDetail={results.omittedDetail} />

        {/* Key Metrics */}
        <ColumnLayout columns={6} variant="text-grid">
          <Box>
            <Box variant="awsui-key-label">{intl.formatMessage(messages.kpiTotalCost)}</Box>
            <Box fontSize="heading-l">
              {results.totalCost !== null && results.totalCost !== undefined
                ? formatUsDollars(results.totalCost as number, { fractionDigits: 4 })
                : notAvailable}
            </Box>
          </Box>
          <Box>
            <Box variant="awsui-key-label">{intl.formatMessage(messages.kpiAvgCostPerPage)}</Box>
            <Box fontSize="heading-l">
              {avgCostPerPage !== null ? formatUsDollars(avgCostPerPage, { fractionDigits: 4 }) : notAvailable}
            </Box>
          </Box>
          <Box>
            <Box variant="awsui-key-label">
              {intl.formatMessage(messages.kpiAvgConfidence)}
              <MetricInfo metric="Avg Confidence" />
            </Box>
            <Box fontSize="heading-l">
              {results.averageConfidence !== null && results.averageConfidence !== undefined
                ? formatPercent(results.averageConfidence as number, { fractionDigits: 1 })
                : notAvailable}
            </Box>
          </Box>
          <Box>
            <Box variant="awsui-key-label">
              {intl.formatMessage(messages.kpiAvgAccuracy)}
              <MetricInfo metric="Avg Accuracy" />
            </Box>
            <Box fontSize="heading-l">
              {results.overallAccuracy !== null && results.overallAccuracy !== undefined
                ? formatFixed(results.overallAccuracy as number, 3)
                : notAvailable}
            </Box>
          </Box>
          <Box>
            <Box variant="awsui-key-label">
              {intl.formatMessage(messages.kpiAvgWeightedScore)}
              <MetricInfo metric="Avg Weighted Score" />
            </Box>
            <Box fontSize="heading-l">{averageWeightedScore !== null ? formatFixed(averageWeightedScore, 3) : notAvailable}</Box>
          </Box>
          {/* Excluded Docs KPI — surfaced only when a run has no-op documents
              (class has no extractable schema). Hidden on the happy path so
              the KPI row stays lean for the common case; visible with a
              count + info icon whenever the excluded set is non-empty so the
              drop from filesCount is explicit. */}
          {Number(results.excludedDocumentCount ?? 0) > 0 && (
            <Box>
              <Box variant="awsui-key-label">
                {intl.formatMessage(messages.kpiExcludedDocs)}
                <MetricInfo metric="Excluded Docs" />
              </Box>
              <Box fontSize="heading-l">{Number(results.excludedDocumentCount)}</Box>
            </Box>
          )}
          <Box>
            <Box variant="awsui-key-label">{intl.formatMessage(messages.kpiDuration)}</Box>
            <Box fontSize="heading-l">
              {results.createdAt && results.completedAt
                ? (() => {
                    const duration = new Date(results.completedAt as string).getTime() - new Date(results.createdAt as string).getTime();
                    const minutes = Math.floor(duration / 60000);
                    const seconds = Math.floor((duration % 60000) / 1000);
                    return minutes > 0
                      ? intl.formatMessage(messages.durationMinutes, { minutes, seconds })
                      : intl.formatMessage(messages.durationSeconds, { seconds });
                  })()
                : notAvailable}
            </Box>
          </Box>
          {Boolean(results.configVersion) && (
            <Box>
              <Box variant="awsui-key-label">{intl.formatMessage(messages.kpiConfigProfile)}</Box>
              <Box fontSize="heading-l">
                {formatConfigVersionLink(results.configVersion as string, versions, undefined, undefined, linkConfiguration)}
              </Box>
            </Box>
          )}
        </ColumnLayout>

        {/* Weighted Overall Scores Distribution Chart */}
        {scoredDocumentCount > 0 && (
          <Container
            header={
              <Header
                variant="h3"
                actions={
                  <Select
                    selectedOption={chartTypeOptions.find((option) => option.value === chartType.value) ?? chartTypeOptions[0]}
                    onChange={({ detail }) => setChartType(detail.selectedOption)}
                    options={chartTypeOptions}
                    placeholder={intl.formatMessage(messages.selectChartType)}
                  />
                }
                description={(() => {
                  // Chart-header subtitle: "N documents · X scored · Y excluded".
                  // Total-only ("N documents") when nothing is excluded, so the
                  // subtitle still gives useful context on the happy path without
                  // shouting about an exclusion condition that doesn't exist.
                  const scored = scoredDocumentCount;
                  const excluded = Number(results.excludedDocumentCount ?? 0);
                  const total = scored + excluded;
                  if (total === 0) return undefined;
                  if (excluded === 0) {
                    return intl.formatMessage(messages.chartDocuments, { total });
                  }
                  return intl.formatMessage(messages.chartDocumentsWithExcluded, { total, scored, excluded });
                })()}
              >
                {intl.formatMessage(messages.chartHeader, { runId: String(results.testRunId) })}
              </Header>
            }
          >
            {(() => {
              const generateChartData = () => {
                // ``parseWeightedOverallScoresFinite`` drops excluded / null / NaN
                // entries — otherwise ``null < 0.1`` in JS silently lands them
                // in the 0.0-0.1 bucket.
                const scores =
                  typeof results.weightedOverallScores === 'string'
                    ? parseWeightedOverallScoresFinite(results.weightedOverallScores)
                    : parseWeightedOverallScoresFinite(results.weightedOverallScores);

                // Create score range buckets
                const buckets: Record<string, { count: number; docs: RangeDoc[] }> = {
                  '0.0-0.1': { count: 0, docs: [] },
                  '0.1-0.2': { count: 0, docs: [] },
                  '0.2-0.3': { count: 0, docs: [] },
                  '0.3-0.4': { count: 0, docs: [] },
                  '0.4-0.5': { count: 0, docs: [] },
                  '0.5-0.6': { count: 0, docs: [] },
                  '0.6-0.7': { count: 0, docs: [] },
                  '0.7-0.8': { count: 0, docs: [] },
                  '0.8-0.9': { count: 0, docs: [] },
                  '0.9-1.0': { count: 0, docs: [] },
                };

                Object.entries(scores).forEach(([docId, score]) => {
                  let bucket;
                  if (score < 0.1) bucket = '0.0-0.1';
                  else if (score < 0.2) bucket = '0.1-0.2';
                  else if (score < 0.3) bucket = '0.2-0.3';
                  else if (score < 0.4) bucket = '0.3-0.4';
                  else if (score < 0.5) bucket = '0.4-0.5';
                  else if (score < 0.6) bucket = '0.5-0.6';
                  else if (score < 0.7) bucket = '0.6-0.7';
                  else if (score < 0.8) bucket = '0.7-0.8';
                  else if (score < 0.9) bucket = '0.8-0.9';
                  else bucket = '0.9-1.0';

                  buckets[bucket].count++;
                  buckets[bucket].docs.push({ docId, score });
                });

                let maxCount = 0;
                const mappedData = Object.entries(buckets).map(([range, data]) => {
                  if (data.count > maxCount) {
                    maxCount = data.count;
                  }

                  const sortedDocs = data.docs.sort((a, b) => b.score - a.score);
                  const topDocs = sortedDocs.slice(0, 3);

                  let tooltip = intl.formatMessage(messages.chartTooltipRange, { count: data.count, range }) + '\n\n';
                  topDocs.forEach((doc) => {
                    tooltip += intl.formatMessage(messages.chartTooltipDoc, { docId: doc.docId, score: formatFixed(doc.score, 3) }) + '\n';
                  });
                  if (data.docs.length > 3) {
                    tooltip += '\n' + intl.formatMessage(messages.chartTooltipMore, { count: data.docs.length - 3 });
                  }

                  return {
                    x: range,
                    y: data.count,
                    tooltip: tooltip,
                  };
                });

                return { mappedData, maxCount, buckets };
              };

              const { mappedData, maxCount: _maxCount, buckets } = generateChartData();

              const chartData = mappedData.map((item) => ({
                range: item.x,
                count: item.y,
                tooltip: item.tooltip,
              }));

              return (
                <ResponsiveContainer width="100%" height={320}>
                  {chartType.value === 'bar' ? (
                    <BarChart data={chartData} margin={{ top: 20, right: 20, left: 20, bottom: 20 }}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis
                        dataKey="range"
                        angle={-45}
                        textAnchor="end"
                        height={55}
                        interval={0}
                        label={{ value: intl.formatMessage(messages.chartXAxis), position: 'insideBottom', offset: -8 }}
                      />
                      <YAxis
                        label={{
                          value: intl.formatMessage(messages.chartYAxis),
                          angle: -90,
                          position: 'insideLeft',
                          style: { textAnchor: 'middle' },
                        }}
                      />
                      <Tooltip
                        formatter={(value, _name) => [value, intl.formatMessage(messages.chartYAxis)]}
                        labelFormatter={(label) => intl.formatMessage(messages.chartScoreRange, { range: String(label) })}
                      />
                      <Bar
                        dataKey="count"
                        fill="#0073bb"
                        // eslint-disable-next-line @typescript-eslint/no-explicit-any
                        onClick={(data: any) => {
                          const range = data.range as string;
                          if (range && buckets[range] && buckets[range].docs.length > 0) {
                            const docs = buckets[range].docs.sort((a, b) => b.score - a.score);
                            setSelectedRangeData({ range, docs });
                            setTimeout(() => {
                              setShowDocumentsModal(true);
                            }, 0);
                          }
                        }}
                      />
                    </BarChart>
                  ) : (
                    <LineChart data={chartData} margin={{ top: 20, right: 20, left: 20, bottom: 20 }}>
                      <CartesianGrid strokeDasharray="3 3" />
                      <XAxis
                        dataKey="range"
                        angle={-45}
                        textAnchor="end"
                        height={55}
                        interval={0}
                        label={{ value: intl.formatMessage(messages.chartXAxis), position: 'insideBottom', offset: -8 }}
                      />
                      <YAxis
                        label={{
                          value: intl.formatMessage(messages.chartYAxis),
                          angle: -90,
                          position: 'insideLeft',
                          style: { textAnchor: 'middle' },
                        }}
                      />
                      <Tooltip
                        formatter={(value, _name) => [value, intl.formatMessage(messages.chartYAxis)]}
                        labelFormatter={(label) => intl.formatMessage(messages.chartScoreRange, { range: String(label) })}
                      />
                      <Line
                        type="monotone"
                        dataKey="count"
                        stroke="#0073bb"
                        strokeWidth={2}
                        dot={{ fill: '#0073bb', strokeWidth: 2, r: 4, cursor: 'pointer' }}
                        activeDot={{
                          r: 6,
                          cursor: 'pointer',
                          // eslint-disable-next-line @typescript-eslint/no-explicit-any
                          onClick: (data: any) => {
                            const range = data.payload.range as string;
                            if (range && buckets[range] && buckets[range].docs.length > 0) {
                              const docs = buckets[range].docs.sort((a: RangeDoc, b: RangeDoc) => b.score - a.score);
                              setSelectedRangeData({ range, docs });
                              setTimeout(() => {
                                setShowDocumentsModal(true);
                              }, 0);
                            }
                          },
                        }}
                      />
                    </LineChart>
                  )}
                </ResponsiveContainer>
              );
            })()}
          </Container>
        )}

        {/* Lowest Scoring Documents Table. Suppressed for a draft-labeling run:
            nothing was scored, so the table rendered its headers over an empty
            body — directly under an alert explaining that there are no scores. */}
        {scoredDocumentCount > 0 && !results.isDraftLabeling && (
          <Container
            header={
              <Header
                actions={
                  <Select
                    selectedOption={lowestScoreCount}
                    onChange={({ detail }) => setLowestScoreCount(detail.selectedOption)}
                    options={[
                      { label: '5', value: '5' },
                      { label: '10', value: '10' },
                      { label: '20', value: '20' },
                      { label: '50', value: '50' },
                    ]}
                    placeholder={intl.formatMessage(messages.selectCount)}
                  />
                }
              >
                {intl.formatMessage(messages.lowestHeader)}
              </Header>
            }
          >
            {(() => {
              // ``parseWeightedOverallScoresFinite`` drops excluded / null / NaN
              // entries so a stray null can't sort to the front and render
              // as "null.toFixed(3)".
              const scores =
                typeof results.weightedOverallScores === 'string'
                  ? parseWeightedOverallScoresFinite(results.weightedOverallScores)
                  : parseWeightedOverallScoresFinite(results.weightedOverallScores);

              const sortedDocs = Object.entries(scores)
                .map(([docId, score]) => ({ docId, score }))
                .sort((a, b) => a.score - b.score)
                .slice(0, Number(lowestScoreCount.value));

              return (
                <Table
                  resizableColumns
                  items={sortedDocs}
                  columnDefinitions={[
                    {
                      id: 'docId',
                      header: intl.formatMessage(messages.colDocumentId),
                      cell: (item) => (
                        <Button
                          variant="link"
                          onClick={() => {
                            const urlPath = item.docId.replace(/\//g, '%252F');
                            window.open(`#/documents/${urlPath}`, '_blank');
                          }}
                        >
                          {item.docId}
                        </Button>
                      ),
                    },
                    {
                      id: 'score',
                      header: intl.formatMessage(messages.colWeightedOverallScore),
                      cell: (item) => formatFixed(item.score as number, 3),
                    },
                  ]}
                  variant="embedded"
                  contentDensity="compact"
                />
              );
            })()}
          </Container>
        )}

        {/* Above the breakdown tables on purpose: a wrong class invalidates the
            field numbers below it, so it should be read first. */}
        <ClassificationErrorsPanel classificationErrors={classificationErrors} testSetId={results.testSetId as string | undefined} />

        {/* Breakdown Tables. A draft-labeling run keeps its COST breakdown — it
            spends real money and that is worth seeing — but not the accuracy
            tables, which the backend fills with structural zeros. "Classification:
            Page Level Accuracy 0.000" on a run that scored nothing asserts total
            failure where the honest answer is "not applicable". */}
        {(costBreakdown || accuracyBreakdown || splitClassificationMetrics || gradedPacketMetrics || fieldMetrics) && (
          <ComprehensiveBreakdown
            costBreakdown={costBreakdown}
            accuracyBreakdown={results.isDraftLabeling ? null : accuracyBreakdown}
            splitClassificationMetrics={results.isDraftLabeling ? null : splitClassificationMetrics}
            gradedPacketMetrics={results.isDraftLabeling ? null : gradedPacketMetrics}
            fieldMetrics={results.isDraftLabeling ? null : fieldMetrics}
            averageWeightedScore={results.isDraftLabeling ? null : averageWeightedScore}
            confidenceMetrics={results.isDraftLabeling ? null : results.confidenceMetrics}
          />
        )}
      </SpaceBetween>

      <Modal
        visible={showReRunModal}
        onDismiss={() => {
          setShowReRunModal(false);
          setReRunContext('');
          setReRunNumberOfFiles('');
        }}
        header={intl.formatMessage(messages.reRunHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button
                variant="link"
                onClick={() => {
                  setShowReRunModal(false);
                  setReRunContext('');
                  setReRunNumberOfFiles('');
                }}
              >
                {intl.formatMessage(messages.reRunCancel)}
              </Button>
              <Button variant="primary" onClick={handleReRun} loading={reRunLoading}>
                {intl.formatMessage(messages.reRunSubmit)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          {reRunProblem && (
            <Alert type="error" dismissible onDismiss={() => setReRunProblem(null)} header={intl.formatMessage(messages.reRunFailedHeader)}>
              {reRunProblemText(reRunProblem)}
            </Alert>
          )}
          <Box>
            <FormattedMessage {...messages.reRunTestSet} values={{ strong, name: String(results?.testSetName || notAvailable) }} />
            <br />
            <FormattedMessage
              {...messages.reRunPattern}
              values={{
                strong,
                pattern:
                  testSetStatus === 'NOT_FOUND'
                    ? intl.formatMessage(messages.testSetNotFound)
                    : testSetFilePattern || intl.formatMessage(messages.uploadedFiles),
              }}
            />
            <br />
            <FormattedMessage
              {...messages.reRunFiles}
              values={{
                strong,
                files:
                  testSetStatus === 'NOT_FOUND'
                    ? intl.formatMessage(messages.testSetDeleted)
                    : testSetFileCount !== null
                      ? intl.formatMessage(messages.fileCount, { count: testSetFileCount })
                      : intl.formatMessage(messages.loadingShort),
              }}
            />
          </Box>
          <FormField
            label={intl.formatMessage(messages.numberOfFiles)}
            // Same reasoning as TestRunner: an unknown maximum must not render as
            // a maximum of zero.
            description={
              testSetFileCount
                ? intl.formatMessage(messages.numberOfFilesHintMax, { max: testSetFileCount })
                : intl.formatMessage(messages.numberOfFilesHint)
            }
          >
            <Input
              value={reRunNumberOfFiles}
              onChange={({ detail }) => {
                const value = detail.value;

                // Allow empty value
                if (value === '') {
                  setReRunNumberOfFiles('');
                  return;
                }

                // Only allow digits (reject any non-digit characters)
                if (!/^\d+$/.test(value)) {
                  return; // Don't update state if invalid characters
                }

                // Check range
                const num = parseInt(value, 10);
                if (num > 0 && num <= (testSetFileCount || 0)) {
                  setReRunNumberOfFiles(value);
                }
                // If number is too large, don't update the state (prevents typing)
              }}
              placeholder={intl.formatMessage(messages.numberOfFilesPlaceholder, { max: testSetFileCount || 0 })}
              type="text"
              inputMode="numeric"
            />
          </FormField>
          <FormField
            label={intl.formatMessage(messages.reRunContextLabel)}
            description={intl.formatMessage(messages.reRunContextDescription)}
          >
            <Textarea
              value={reRunContext}
              onChange={({ detail }) => setReRunContext(detail.value)}
              placeholder={intl.formatMessage(messages.reRunContextPlaceholder)}
              rows={3}
            />
          </FormField>
        </SpaceBetween>
      </Modal>

      <Modal
        visible={showDocumentsModal}
        onDismiss={() => setShowDocumentsModal(false)}
        header={intl.formatMessage(messages.rangeHeader, { range: selectedRangeData?.range || '' })}
        size="medium"
      >
        <Box>
          {selectedRangeData && selectedRangeData.docs?.length > 0 ? (
            <Table
              resizableColumns
              items={selectedRangeData.docs}
              columnDefinitions={[
                {
                  id: 'docId',
                  header: intl.formatMessage(messages.colDocumentId),
                  cell: (item) => (
                    <Button
                      variant="link"
                      onClick={() => {
                        const urlPath = item.docId.replace(/\//g, '%252F');
                        window.open(`#/documents/${urlPath}`, '_blank');
                      }}
                    >
                      {item.docId}
                    </Button>
                  ),
                },
                {
                  id: 'score',
                  header: intl.formatMessage(messages.colScore),
                  cell: (item) => formatFixed(item.score, 3),
                },
              ]}
              variant="embedded"
              contentDensity="compact"
            />
          ) : (
            <Box>{intl.formatMessage(messages.rangeEmpty)}</Box>
          )}
        </Box>
      </Modal>

      <Modal
        visible={showConfigExportModal}
        onDismiss={() => setShowConfigExportModal(false)}
        header={intl.formatMessage(messages.exportHeader)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowConfigExportModal(false)}>
                {intl.formatMessage(messages.exportCancel)}
              </Button>
              <Button variant="primary" onClick={handleConfigExport}>
                {intl.formatMessage(messages.exportSubmit)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween direction="vertical" size="l">
          <RunConfigExportAlert problem={exportProblem} onDismiss={() => setExportProblem(null)} />
          <FormField label={intl.formatMessage(messages.exportFormat)}>
            <RadioGroup
              value={configExportFormat}
              onChange={({ detail }) => setConfigExportFormat(detail.value)}
              items={[
                { value: 'json', label: 'JSON' },
                { value: 'yaml', label: 'YAML' },
              ]}
            />
          </FormField>
          <FormField label={intl.formatMessage(messages.exportFileName)}>
            <Input
              value={configExportFileName}
              onChange={({ detail }) => setConfigExportFileName(detail.value)}
              placeholder={intl.formatMessage(messages.exportFileNamePlaceholder)}
            />
          </FormField>
        </SpaceBetween>
      </Modal>
    </Container>
  );
};

export default TestResults;
