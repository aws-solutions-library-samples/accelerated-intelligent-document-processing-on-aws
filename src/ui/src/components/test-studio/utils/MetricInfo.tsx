// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import {
  defineMessages,
  FormattedMessage,
  useIntl,
  type IntlShape,
  type MessageDescriptor,
  type NoMessageValues,
  type TypedMessageDescriptor,
} from 'react-intl';
import { Popover, Icon, Link, Box } from '@cloudscape-design/components';
import { ConsoleLogger } from 'aws-amplify/utils';

const logger = new ConsoleLogger('MetricInfo');

interface MetricConfig {
  description: TypedMessageDescriptor<NoMessageValues>;
  docsUrl?: string;
}

const messages = defineMessages<{
  learnMore: NoMessageValues;
  ariaLabel: { readonly metric: string };
}>({
  learnMore: {
    id: 'testStudio.metricInfo.learnMore',
    defaultMessage: 'Learn more',
    description: 'External link at the end of the text of a metric information icon in Test Studio; it opens a page explaining the metric.',
  },
  ariaLabel: {
    id: 'testStudio.metricInfo.ariaLabel',
    defaultMessage: 'Information about the {metric} metric',
    description:
      'Accessible label of the information icon beside a metric in the Test Studio tables. {metric} is the name of the metric, from the testStudio.metricInfo.name messages, such as AUROC or Avg Accuracy.',
  },
});

// The explanation each metric's information icon shows, as messages.
const descriptions = defineMessages({
  auroc: {
    id: 'testStudio.metricInfo.auroc',
    defaultMessage: 'Area Under ROC Curve - how well confidence distinguishes correct from incorrect (1.0 = perfect, 0.5 = random)',
    description:
      'Text of the information icon beside the AUROC metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  aurocIncludingEmpty: {
    id: 'testStudio.metricInfo.aurocIncludingEmpty',
    defaultMessage:
      'AUROC over every scored field, including fields the extractor returned empty. AUROC above leaves empty predictions out, so a large gap means the confidence scorer ranks missed fields wrongly',
    description:
      'Text of the information icon beside the "AUROC incl. Empty Values" row in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  emptyPredictions: {
    id: 'testStudio.metricInfo.emptyPredictions',
    defaultMessage:
      'Fields the extractor returned no value for, how many of them were wrong (a value was expected), and the AUROC over those fields alone. Below 0.5 means missed fields score higher than correctly empty ones',
    description:
      'Text of the information icon beside the "Empty Predictions" row in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  ece: {
    id: 'testStudio.metricInfo.ece',
    defaultMessage: 'Expected Calibration Error - how far confidence is from actual accuracy (0.0 = perfect)',
    description:
      'Text of the information icon beside the ECE metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  brier: {
    id: 'testStudio.metricInfo.brier',
    defaultMessage: 'Brier Score - mean squared error between confidence and correctness (0.0 = perfect)',
    description:
      'Text of the information icon beside the Brier metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  ecarb30: {
    id: 'testStudio.metricInfo.ecarb30',
    defaultMessage: 'Error Capture at 30% Budget - % errors caught reviewing lowest-confidence 30% of data',
    description:
      'Text of the information icon beside the ECARB@30 metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  accuracy: {
    id: 'testStudio.metricInfo.accuracy',
    defaultMessage: 'Accuracy - ratio of correct predictions to total predictions: (TP+TN)/(TP+TN+FP+FN)',
    description:
      'Text of the information icon beside the Accuracy metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  precision: {
    id: 'testStudio.metricInfo.precision',
    defaultMessage:
      'Precision - ratio of true positives to predicted positives: TP/(TP+FP). Measures how many predicted matches are correct',
    description:
      'Text of the information icon beside the Precision metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  recall: {
    id: 'testStudio.metricInfo.recall',
    defaultMessage:
      'Recall (Sensitivity) - ratio of true positives to actual positives: TP/(TP+FN). Measures how many actual matches were found',
    description:
      'Text of the information icon beside the Recall metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  f1: {
    id: 'testStudio.metricInfo.f1',
    defaultMessage: 'F1 Score - harmonic mean of precision and recall: 2*(Precision*Recall)/(Precision+Recall). Balances both metrics',
    description:
      'Text of the information icon beside the F1 metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  tp: {
    id: 'testStudio.metricInfo.tp',
    defaultMessage: 'True Positives - number of correct positive predictions (predicted match, actual match)',
    description:
      'Text of the information icon beside the TP metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  fp: {
    id: 'testStudio.metricInfo.fp',
    defaultMessage: 'False Positives - number of incorrect positive predictions (predicted match, actual non-match)',
    description:
      'Text of the information icon beside the FP metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  tn: {
    id: 'testStudio.metricInfo.tn',
    defaultMessage: 'True Negatives - number of correct negative predictions (predicted non-match, actual non-match)',
    description:
      'Text of the information icon beside the TN metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  fn: {
    id: 'testStudio.metricInfo.fn',
    defaultMessage: 'False Negatives - number of incorrect negative predictions (predicted non-match, actual match)',
    description:
      'Text of the information icon beside the FN metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  falseAlarmRate: {
    id: 'testStudio.metricInfo.falseAlarmRate',
    defaultMessage:
      'False Alarm Rate (False Positive Rate) - ratio of false positives to actual negatives: FP/(FP+TN). Measures incorrect positive predictions',
    description:
      'Text of the information icon beside the False Alarm Rate metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  falseDiscoveryRate: {
    id: 'testStudio.metricInfo.falseDiscoveryRate',
    defaultMessage:
      'False Discovery Rate - ratio of false positives to predicted positives: FP/(FP+TP). Measures unreliability of positive predictions',
    description:
      'Text of the information icon beside the False Discovery Rate metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  avgConfidence: {
    id: 'testStudio.metricInfo.avgConfidence',
    defaultMessage: 'Average Confidence - mean confidence score across all predictions. Higher values indicate model certainty',
    description:
      'Text of the information icon beside the Avg Confidence metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  avgAccuracy: {
    id: 'testStudio.metricInfo.avgAccuracy',
    defaultMessage: 'Average Accuracy - mean accuracy across all documents in the test run',
    description:
      'Text of the information icon beside the Avg Accuracy metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  avgWeightedScore: {
    id: 'testStudio.metricInfo.avgWeightedScore',
    defaultMessage:
      'Average Weighted Overall Score - mean weighted score across all documents, where each document score is weighted by field importance',
    description:
      'Text of the information icon beside the Avg Weighted Score metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  excludedDocs: {
    id: 'testStudio.metricInfo.excludedDocs',
    defaultMessage:
      'Documents excluded from scoring because every section was classified into a class with no extractable schema (either no attributes defined in the config, or the class was auto-classified but never configured). These docs are not included in the histogram, the lowest-scores table, or the run-level average — nothing was extracted and nothing was expected to be extracted, so a 0.000 score would misrepresent extraction quality.',
    description:
      'Text of the information icon beside the Excluded Docs metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  coverageRatio: {
    id: 'testStudio.metricInfo.coverageRatio',
    defaultMessage:
      'Coverage Ratio - percentage of fields that have confidence scores. Shows how many fields the model provided confidence values for',
    description:
      'Text of the information icon beside the Coverage Ratio metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  pageLevelAccuracy: {
    id: 'testStudio.metricInfo.pageLevelAccuracy',
    defaultMessage: 'Page Level Accuracy - percentage of pages correctly classified into document types',
    description:
      'Text of the information icon beside the Page Level Accuracy metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  splitAccuracyWithOrder: {
    id: 'testStudio.metricInfo.splitAccuracyWithOrder',
    defaultMessage: 'Split Accuracy With Order - percentage of document splits that are correct including the order of splits',
    description:
      'Text of the information icon beside the Split Accuracy With Order metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  correctlySplitWithOrder: {
    id: 'testStudio.metricInfo.correctlySplitWithOrder',
    defaultMessage: 'Correctly Split With Order - number of document splits that match the expected splits in the correct order',
    description:
      'Text of the information icon beside the Correctly Split With Order metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  splitAccuracyWithoutOrder: {
    id: 'testStudio.metricInfo.splitAccuracyWithoutOrder',
    defaultMessage: 'Split Accuracy Without Order - percentage of document splits that are correct ignoring the order',
    description:
      'Text of the information icon beside the Split Accuracy Without Order metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  correctlySplitWithoutOrder: {
    id: 'testStudio.metricInfo.correctlySplitWithoutOrder',
    defaultMessage: 'Correctly Split Without Order - number of document splits that match the expected splits regardless of order',
    description:
      'Text of the information icon beside the Correctly Split Without Order metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  correctlyClassifiedPages: {
    id: 'testStudio.metricInfo.correctlyClassifiedPages',
    defaultMessage: 'Correctly Classified Pages - number of pages that were correctly classified into their document types',
    description:
      'Text of the information icon beside the Correctly Classified Pages metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  totalPages: {
    id: 'testStudio.metricInfo.totalPages',
    defaultMessage: 'Total Pages - total number of pages processed in the document splitting task',
    description:
      'Text of the information icon beside the Total Pages metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  totalSplits: {
    id: 'testStudio.metricInfo.totalSplits',
    defaultMessage: 'Total Splits - total number of document splits identified in the processing',
    description:
      'Text of the information icon beside the Total Splits metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
});

/** A metric an information icon explains, by the key of its explanation above. */
export type MetricKey = keyof typeof descriptions;

interface MetricInfoProps {
  metric: MetricKey;
}

// The name of each metric in its icon's accessible label ("Information about the {metric} metric").
const names = defineMessages<Record<MetricKey, NoMessageValues>>({
  auroc: {
    id: 'testStudio.metricInfo.name.auroc',
    defaultMessage: 'AUROC',
    description:
      'Name of the AUROC metric (area under the ROC curve) in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric". An abbreviation; keep it as written.',
  },
  aurocIncludingEmpty: {
    id: 'testStudio.metricInfo.name.aurocIncludingEmpty',
    defaultMessage: 'AUROC incl. Empty Values',
    description:
      'Name of the AUROC metric counted over every field, empty predictions included, in the accessible label of its information icon in the Test Studio results: "Information about the {metric} metric". Use the wording of the row it explains (testStudio.results.aurocIncludingEmpty).',
  },
  emptyPredictions: {
    id: 'testStudio.metricInfo.name.emptyPredictions',
    defaultMessage: 'Empty Predictions',
    description:
      'Name of the metric about the fields the extractor returned empty, in the accessible label of its information icon in the Test Studio results: "Information about the {metric} metric". Use the wording of the row it explains (testStudio.results.emptyPredictions).',
  },
  ece: {
    id: 'testStudio.metricInfo.name.ece',
    defaultMessage: 'ECE',
    description:
      'Name of the ECE metric (expected calibration error) in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric". An abbreviation; keep it as written.',
  },
  brier: {
    id: 'testStudio.metricInfo.name.brier',
    defaultMessage: 'Brier',
    description:
      'Name of the Brier score metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric". A proper name.',
  },
  ecarb30: {
    id: 'testStudio.metricInfo.name.ecarb30',
    defaultMessage: 'ECARB@30',
    description:
      'Name of the ECARB@30 metric (errors caught at a 30% review budget) in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric". An abbreviation; keep it as written.',
  },
  accuracy: {
    id: 'testStudio.metricInfo.name.accuracy',
    defaultMessage: 'Accuracy',
    description:
      'Name of the accuracy metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  precision: {
    id: 'testStudio.metricInfo.name.precision',
    defaultMessage: 'Precision',
    description:
      'Name of the precision metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  recall: {
    id: 'testStudio.metricInfo.name.recall',
    defaultMessage: 'Recall',
    description:
      'Name of the recall metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  f1: {
    id: 'testStudio.metricInfo.name.f1',
    defaultMessage: 'F1',
    description:
      'Name of the F1 score metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric". An abbreviation; keep it as written.',
  },
  tp: {
    id: 'testStudio.metricInfo.name.tp',
    defaultMessage: 'TP',
    description:
      'Name of the true positives metric (TP) in the accessible label of its information icon in the Test Studio field metrics table: "Information about the {metric} metric". An abbreviation; keep it as written.',
  },
  fp: {
    id: 'testStudio.metricInfo.name.fp',
    defaultMessage: 'FP',
    description:
      'Name of the false positives metric (FP) in the accessible label of its information icon in the Test Studio field metrics table: "Information about the {metric} metric". An abbreviation; keep it as written.',
  },
  tn: {
    id: 'testStudio.metricInfo.name.tn',
    defaultMessage: 'TN',
    description:
      'Name of the true negatives metric (TN) in the accessible label of its information icon in the Test Studio field metrics table: "Information about the {metric} metric". An abbreviation; keep it as written.',
  },
  fn: {
    id: 'testStudio.metricInfo.name.fn',
    defaultMessage: 'FN',
    description:
      'Name of the false negatives metric (FN) in the accessible label of its information icon in the Test Studio field metrics table: "Information about the {metric} metric". An abbreviation; keep it as written.',
  },
  falseAlarmRate: {
    id: 'testStudio.metricInfo.name.falseAlarmRate',
    defaultMessage: 'False Alarm Rate',
    description:
      'Name of the false alarm rate metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  falseDiscoveryRate: {
    id: 'testStudio.metricInfo.name.falseDiscoveryRate',
    defaultMessage: 'False Discovery Rate',
    description:
      'Name of the false discovery rate metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  avgConfidence: {
    id: 'testStudio.metricInfo.name.avgConfidence',
    defaultMessage: 'Avg Confidence',
    description:
      'Name of the average confidence metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric". Avg is short for average.',
  },
  avgAccuracy: {
    id: 'testStudio.metricInfo.name.avgAccuracy',
    defaultMessage: 'Avg Accuracy',
    description:
      'Name of the average accuracy metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric". Avg is short for average.',
  },
  avgWeightedScore: {
    id: 'testStudio.metricInfo.name.avgWeightedScore',
    defaultMessage: 'Avg Weighted Score',
    description:
      'Name of the average weighted overall score metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric". Avg is short for average.',
  },
  excludedDocs: {
    id: 'testStudio.metricInfo.name.excludedDocs',
    defaultMessage: 'Excluded Docs',
    description:
      'Name of the count of documents left out of scoring, in the accessible label of its information icon on the Test Studio results page: "Information about the {metric} metric". Docs is short for documents.',
  },
  coverageRatio: {
    id: 'testStudio.metricInfo.name.coverageRatio',
    defaultMessage: 'Coverage Ratio',
    description:
      'Name of the share of fields that have a confidence score, in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  pageLevelAccuracy: {
    id: 'testStudio.metricInfo.name.pageLevelAccuracy',
    defaultMessage: 'Page Level Accuracy',
    description:
      'Name of the page-level classification accuracy metric in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  splitAccuracyWithOrder: {
    id: 'testStudio.metricInfo.name.splitAccuracyWithOrder',
    defaultMessage: 'Split Accuracy With Order',
    description:
      'Name of the document-splitting accuracy metric that counts the order of the parts, in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  correctlySplitWithOrder: {
    id: 'testStudio.metricInfo.name.correctlySplitWithOrder',
    defaultMessage: 'Correctly Split With Order',
    description:
      'Name of the count of documents split correctly and in order, in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  splitAccuracyWithoutOrder: {
    id: 'testStudio.metricInfo.name.splitAccuracyWithoutOrder',
    defaultMessage: 'Split Accuracy Without Order',
    description:
      'Name of the document-splitting accuracy metric that ignores the order of the parts, in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  correctlySplitWithoutOrder: {
    id: 'testStudio.metricInfo.name.correctlySplitWithoutOrder',
    defaultMessage: 'Correctly Split Without Order',
    description:
      'Name of the count of documents split correctly, whatever the order, in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  correctlyClassifiedPages: {
    id: 'testStudio.metricInfo.name.correctlyClassifiedPages',
    defaultMessage: 'Correctly Classified Pages',
    description:
      'Name of the count of pages classified correctly, in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  totalPages: {
    id: 'testStudio.metricInfo.name.totalPages',
    defaultMessage: 'Total Pages',
    description:
      'Name of the count of pages processed, in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
  totalSplits: {
    id: 'testStudio.metricInfo.name.totalSplits',
    defaultMessage: 'Total Splits',
    description:
      'Name of the count of document parts found, in the accessible label of its information icon in the Test Studio tables: "Information about the {metric} metric".',
  },
});

// Centralized metric definitions
const METRIC_CONFIGS: Record<MetricKey, MetricConfig> = {
  auroc: {
    description: descriptions.auroc,
    docsUrl: 'https://en.wikipedia.org/wiki/Receiver_operating_characteristic#Area_under_the_curve',
  },
  aurocIncludingEmpty: { description: descriptions.aurocIncludingEmpty },
  emptyPredictions: { description: descriptions.emptyPredictions },
  ece: { description: descriptions.ece, docsUrl: 'https://en.wikipedia.org/wiki/Calibration_(statistics)' },
  brier: { description: descriptions.brier, docsUrl: 'https://en.wikipedia.org/wiki/Brier_score' },
  ecarb30: {
    description: descriptions.ecarb30,
    docsUrl: 'https://awslabs.github.io/stickler/Advanced/confidence-metrics/#error-capture-at-review-budget',
  },
  accuracy: {
    description: descriptions.accuracy,
    docsUrl: 'https://en.wikipedia.org/wiki/Accuracy_and_precision#In_binary_classification',
  },
  precision: { description: descriptions.precision, docsUrl: 'https://en.wikipedia.org/wiki/Precision_and_recall#Precision' },
  recall: { description: descriptions.recall, docsUrl: 'https://en.wikipedia.org/wiki/Precision_and_recall#Recall' },
  f1: { description: descriptions.f1, docsUrl: 'https://en.wikipedia.org/wiki/F-score' },
  tp: { description: descriptions.tp },
  fp: { description: descriptions.fp },
  tn: { description: descriptions.tn },
  fn: { description: descriptions.fn },
  falseAlarmRate: { description: descriptions.falseAlarmRate, docsUrl: 'https://en.wikipedia.org/wiki/False_positive_rate' },
  falseDiscoveryRate: { description: descriptions.falseDiscoveryRate, docsUrl: 'https://en.wikipedia.org/wiki/False_discovery_rate' },
  avgConfidence: { description: descriptions.avgConfidence },
  avgAccuracy: { description: descriptions.avgAccuracy },
  avgWeightedScore: { description: descriptions.avgWeightedScore },
  excludedDocs: { description: descriptions.excludedDocs },
  coverageRatio: { description: descriptions.coverageRatio },
  pageLevelAccuracy: { description: descriptions.pageLevelAccuracy },
  splitAccuracyWithOrder: { description: descriptions.splitAccuracyWithOrder },
  correctlySplitWithOrder: { description: descriptions.correctlySplitWithOrder },
  splitAccuracyWithoutOrder: { description: descriptions.splitAccuracyWithoutOrder },
  correctlySplitWithoutOrder: { description: descriptions.correctlySplitWithoutOrder },
  correctlyClassifiedPages: { description: descriptions.correctlyClassifiedPages },
  totalPages: { description: descriptions.totalPages },
  totalSplits: { description: descriptions.totalSplits },
};

// Backend key to MetricInfo key mappings; TestResults and TestComparison use ACCURACY_BREAKDOWN_METRIC_MAP below
const ACCURACY_METRIC_MAP: Record<string, MetricKey> = {
  accuracy: 'accuracy',
  precision: 'precision',
  recall: 'recall',
  f1: 'f1',
};

/** The keys of a run's accuracy breakdown that have an explanation. */
export const ACCURACY_BREAKDOWN_METRIC_MAP: Record<string, MetricKey> = {
  average_accuracy: 'avgAccuracy',
  avg_confidence: 'avgConfidence',
  f1_score: 'f1',
  false_alarm_rate: 'falseAlarmRate',
  false_discovery_rate: 'falseDiscoveryRate',
  ...ACCURACY_METRIC_MAP,
};

export const SPLIT_METRIC_MAP: Record<string, MetricKey> = {
  page_level_accuracy: 'pageLevelAccuracy',
  split_accuracy_with_order: 'splitAccuracyWithOrder',
  correctly_split_with_order: 'correctlySplitWithOrder',
  split_accuracy_without_order: 'splitAccuracyWithoutOrder',
  correctly_split_without_order: 'correctlySplitWithoutOrder',
  correctly_classified_pages: 'correctlyClassifiedPages',
  total_pages: 'totalPages',
  total_splits: 'totalSplits',
};

// The names the results page and the comparison give a row they build from a backend key: the
// accuracy breakdown, the split classification metrics and the graded packet metrics.
const rowNames = defineMessages({
  accuracy: {
    id: 'testStudio.metricInfo.rowName.accuracy',
    defaultMessage: 'Accuracy',
    description:
      'Name of a row of the extraction metrics on the Test Studio results page and comparison, after "Extraction:": the accuracy of the extracted fields.',
  },
  precision: {
    id: 'testStudio.metricInfo.rowName.precision',
    defaultMessage: 'Precision',
    description:
      'Name of a row of the extraction metrics on the Test Studio results page and comparison, after "Extraction:": the precision of the extracted fields.',
  },
  recall: {
    id: 'testStudio.metricInfo.rowName.recall',
    defaultMessage: 'Recall',
    description:
      'Name of a row of the extraction metrics on the Test Studio results page and comparison, after "Extraction:": the recall of the extracted fields.',
  },
  f1: {
    id: 'testStudio.metricInfo.rowName.f1',
    defaultMessage: 'F1',
    description:
      'Name of a row of the extraction metrics on the Test Studio results page and comparison, after "Extraction:": the F1 score. An abbreviation; keep it as written.',
  },
  f1Score: {
    id: 'testStudio.metricInfo.rowName.f1Score',
    defaultMessage: 'F1 Score',
    description:
      'Name of a row of the extraction metrics on the Test Studio results page and comparison, after "Extraction:": the F1 score (harmonic mean of precision and recall). Keep F1 as written.',
  },
  falseAlarmRate: {
    id: 'testStudio.metricInfo.rowName.falseAlarmRate',
    defaultMessage: 'False Alarm Rate',
    description:
      'Name of a row of the extraction metrics on the Test Studio results page and comparison, after "Extraction:": the false alarm (false positive) rate.',
  },
  falseDiscoveryRate: {
    id: 'testStudio.metricInfo.rowName.falseDiscoveryRate',
    defaultMessage: 'False Discovery Rate',
    description:
      'Name of a row of the extraction metrics on the Test Studio results page and comparison, after "Extraction:": the false discovery rate.',
  },
  averageAccuracy: {
    id: 'testStudio.metricInfo.rowName.averageAccuracy',
    defaultMessage: 'Average Accuracy',
    description:
      'Name of a row of the extraction metrics on the Test Studio results page and comparison, after "Extraction:": the average accuracy.',
  },
  avgConfidence: {
    id: 'testStudio.metricInfo.rowName.avgConfidence',
    defaultMessage: 'Avg Confidence',
    description:
      'Name of a row of the extraction metrics on the Test Studio results page and comparison, after "Extraction:": the average confidence. Avg is short for average.',
  },
  pageLevelAccuracy: {
    id: 'testStudio.metricInfo.rowName.pageLevelAccuracy',
    defaultMessage: 'Page Level Accuracy',
    description:
      'Name of a row of the classification metrics on the Test Studio results page and comparison, after "Classification:": the share of pages classified correctly.',
  },
  splitAccuracyWithOrder: {
    id: 'testStudio.metricInfo.rowName.splitAccuracyWithOrder',
    defaultMessage: 'Split Accuracy With Order',
    description:
      'Name of a row of the classification metrics on the Test Studio results page and comparison, after "Classification:": the share of documents split correctly, counting the order of the parts.',
  },
  splitAccuracyWithoutOrder: {
    id: 'testStudio.metricInfo.rowName.splitAccuracyWithoutOrder',
    defaultMessage: 'Split Accuracy Without Order',
    description:
      'Name of a row of the classification metrics on the Test Studio results page and comparison, after "Classification:": the share of documents split correctly, whatever the order of the parts.',
  },
  correctlySplitWithOrder: {
    id: 'testStudio.metricInfo.rowName.correctlySplitWithOrder',
    defaultMessage: 'Correctly Split With Order',
    description:
      'Name of a row of the classification metrics on the Test Studio results page and comparison, after "Classification:": how many documents were split correctly and in order.',
  },
  correctlySplitWithoutOrder: {
    id: 'testStudio.metricInfo.rowName.correctlySplitWithoutOrder',
    defaultMessage: 'Correctly Split Without Order',
    description:
      'Name of a row of the classification metrics on the Test Studio results page and comparison, after "Classification:": how many documents were split correctly, whatever the order.',
  },
  correctlyClassifiedPages: {
    id: 'testStudio.metricInfo.rowName.correctlyClassifiedPages',
    defaultMessage: 'Correctly Classified Pages',
    description:
      'Name of a row of the classification metrics on the Test Studio results page and comparison, after "Classification:": how many pages were classified correctly.',
  },
  totalPages: {
    id: 'testStudio.metricInfo.rowName.totalPages',
    defaultMessage: 'Total Pages',
    description:
      'Name of a row of the classification metrics on the Test Studio results page and comparison, after "Classification:": how many pages were processed.',
  },
  totalSplits: {
    id: 'testStudio.metricInfo.rowName.totalSplits',
    defaultMessage: 'Total Splits',
    description:
      'Name of a row of the classification metrics on the Test Studio results page and comparison, after "Classification:": how many document parts there are.',
  },
  finalScore: {
    id: 'testStudio.metricInfo.rowName.finalScore',
    defaultMessage: 'Final Score',
    description:
      'Name of a row of the graded document-splitting metrics on the Test Studio results page, after "Classification (graded):": the combined score.',
  },
  clusteringScore: {
    id: 'testStudio.metricInfo.rowName.clusteringScore',
    defaultMessage: 'Clustering Score',
    description:
      'Name of a row of the graded document-splitting metrics on the Test Studio results page, after "Classification (graded):": how well pages were grouped into documents.',
  },
  vMeasure: {
    id: 'testStudio.metricInfo.rowName.vMeasure',
    defaultMessage: 'V Measure',
    description:
      'Name of a row of the graded document-splitting metrics on the Test Studio results page, after "Classification (graded):": the V-measure, a clustering score (a proper name; keep V).',
  },
  randIndex: {
    id: 'testStudio.metricInfo.rowName.randIndex',
    defaultMessage: 'Rand Index',
    description:
      'Name of a row of the graded document-splitting metrics on the Test Studio results page, after "Classification (graded):": the Rand index, a clustering score (Rand is a proper name).',
  },
  avgOrderingScore: {
    id: 'testStudio.metricInfo.rowName.avgOrderingScore',
    defaultMessage: 'Avg Ordering Score',
    description:
      'Name of a row of the graded document-splitting metrics on the Test Studio results page, after "Classification (graded):": the average score for the order of the pages. Avg is short for average.',
  },
});

const ROW_NAMES = new Map<string, MessageDescriptor>([
  ['accuracy', rowNames.accuracy],
  ['precision', rowNames.precision],
  ['recall', rowNames.recall],
  ['f1', rowNames.f1],
  ['f1_score', rowNames.f1Score],
  ['false_alarm_rate', rowNames.falseAlarmRate],
  ['false_discovery_rate', rowNames.falseDiscoveryRate],
  ['average_accuracy', rowNames.averageAccuracy],
  ['avg_confidence', rowNames.avgConfidence],
  ['page_level_accuracy', rowNames.pageLevelAccuracy],
  ['split_accuracy_with_order', rowNames.splitAccuracyWithOrder],
  ['split_accuracy_without_order', rowNames.splitAccuracyWithoutOrder],
  ['correctly_split_with_order', rowNames.correctlySplitWithOrder],
  ['correctly_split_without_order', rowNames.correctlySplitWithoutOrder],
  ['correctly_classified_pages', rowNames.correctlyClassifiedPages],
  ['total_pages', rowNames.totalPages],
  ['total_splits', rowNames.totalSplits],
  ['final_score', rowNames.finalScore],
  ['clustering_score', rowNames.clusteringScore],
  ['v_measure', rowNames.vMeasure],
  ['rand_index', rowNames.randIndex],
  ['avg_ordering_score', rowNames.avgOrderingScore],
]);

/** A backend key spelled out (`f1_score` → `F1 Score`), as the tables named every row before. */
const spelledOut = (key: string): string => key.replace(/_/g, ' ').replace(/\b\w/g, (l) => l.toUpperCase());

/**
 * The name a results or comparison row gives a backend metric key: its message, in the UI's
 * language, or the key spelled out for a key this build does not know (a metric a newer
 * backend reports).
 */
export const metricRowName = (key: string, intl: IntlShape): string => {
  const name = ROW_NAMES.get(key);
  return name ? intl.formatMessage(name) : spelledOut(key);
};

/**
 * MetricInfo component displays an info icon with a tooltip explaining a metric.
 * Used to provide user-friendly explanations for confidence calibration and accuracy metrics.
 */
const MetricInfo: React.FC<MetricInfoProps> = ({ metric }) => {
  const intl = useIntl();
  const config = METRIC_CONFIGS[metric];

  if (!config) {
    logger.warn(`No configuration found for metric: ${metric}`);
    return null;
  }

  const handleClick = (e: React.MouseEvent) => {
    // Stop propagation to prevent table sorting, but don't preventDefault so Popover can open
    e.stopPropagation();
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' || e.key === ' ') {
      // Stop propagation to prevent table sorting and prevent default Space scroll behavior
      e.stopPropagation();
      e.preventDefault();
    }
  };

  return (
    <span
      onClick={handleClick}
      onKeyDown={handleKeyDown}
      style={{ display: 'inline-block' }}
      role="button"
      tabIndex={0}
      aria-label={intl.formatMessage(messages.ariaLabel, { metric: intl.formatMessage(names[metric]) })}
    >
      <Popover
        dismissButton={false}
        position="top"
        size="small"
        triggerType="custom"
        content={
          <Box variant="p">
            <FormattedMessage {...config.description} />
            {config.docsUrl && (
              <>
                {' '}
                <Link href={config.docsUrl} external>
                  <FormattedMessage {...messages.learnMore} />
                </Link>
              </>
            )}
          </Box>
        }
      >
        <Box display="inline" margin={{ left: 'xs' }}>
          <Icon name="status-info" size="small" variant="subtle" />
        </Box>
      </Popover>
    </span>
  );
};

export default MetricInfo;
