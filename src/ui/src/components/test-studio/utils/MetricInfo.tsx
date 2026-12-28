// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues, type TypedMessageDescriptor } from 'react-intl';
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
      'Accessible label of the information icon beside a metric in the Test Studio tables. {metric} is the metric key in English, such as AUROC or Avg Accuracy.',
  },
});

interface MetricInfoProps {
  metric:
    | 'AUROC'
    | 'AUROC_INCLUDING_EMPTY'
    | 'EMPTY_PREDICTIONS'
    | 'ECE'
    | 'Brier'
    | 'ECARB@30'
    | 'Accuracy'
    | 'Precision'
    | 'Recall'
    | 'F1'
    | 'TP'
    | 'FP'
    | 'TN'
    | 'FN'
    | 'False Alarm Rate'
    | 'False Discovery Rate'
    | 'Avg Confidence'
    | 'Avg Accuracy'
    | 'Avg Weighted Score'
    | 'Excluded Docs'
    | 'Coverage Ratio'
    | 'Correctly Split With Order'
    | 'Split Accuracy Without Order'
    | 'Correctly Split Without Order'
    | 'Correctly Classified Pages'
    | 'Total Pages'
    | 'Total Splits'
    | 'Page Level Accuracy'
    | 'Split Accuracy With Order';
}

// Backend key to MetricInfo key mappings (exported for use in TestResults and TestComparison)
export const ACCURACY_METRIC_MAP: Record<string, MetricInfoProps['metric']> = {
  accuracy: 'Accuracy',
  precision: 'Precision',
  recall: 'Recall',
  f1: 'F1',
};

export const SPLIT_METRIC_MAP: Record<string, MetricInfoProps['metric']> = {
  page_level_accuracy: 'Page Level Accuracy',
  split_accuracy_with_order: 'Split Accuracy With Order',
  correctly_split_with_order: 'Correctly Split With Order',
  split_accuracy_without_order: 'Split Accuracy Without Order',
  correctly_split_without_order: 'Correctly Split Without Order',
  correctly_classified_pages: 'Correctly Classified Pages',
  total_pages: 'Total Pages',
  total_splits: 'Total Splits',
};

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
      'Text of the information icon beside the AUROC_INCLUDING_EMPTY metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
  },
  emptyPredictions: {
    id: 'testStudio.metricInfo.emptyPredictions',
    defaultMessage:
      'Fields the extractor returned no value for, how many of them were wrong (a value was expected), and the AUROC over those fields alone. Below 0.5 means missed fields score higher than correctly empty ones',
    description:
      'Text of the information icon beside the EMPTY_PREDICTIONS metric in the Test Studio test results and comparison tables. Abbreviations such as TP, FP, AUROC and ECE are kept as written.',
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

// Centralized metric definitions
const METRIC_CONFIGS: Record<string, MetricConfig> = {
  AUROC: {
    description: descriptions.auroc,
    docsUrl: 'https://en.wikipedia.org/wiki/Receiver_operating_characteristic#Area_under_the_curve',
  },
  AUROC_INCLUDING_EMPTY: { description: descriptions.aurocIncludingEmpty },
  EMPTY_PREDICTIONS: { description: descriptions.emptyPredictions },
  ECE: { description: descriptions.ece, docsUrl: 'https://en.wikipedia.org/wiki/Calibration_(statistics)' },
  Brier: { description: descriptions.brier, docsUrl: 'https://en.wikipedia.org/wiki/Brier_score' },
  'ECARB@30': {
    description: descriptions.ecarb30,
    docsUrl: 'https://awslabs.github.io/stickler/Advanced/confidence-metrics/#error-capture-at-review-budget',
  },
  Accuracy: {
    description: descriptions.accuracy,
    docsUrl: 'https://en.wikipedia.org/wiki/Accuracy_and_precision#In_binary_classification',
  },
  Precision: { description: descriptions.precision, docsUrl: 'https://en.wikipedia.org/wiki/Precision_and_recall#Precision' },
  Recall: { description: descriptions.recall, docsUrl: 'https://en.wikipedia.org/wiki/Precision_and_recall#Recall' },
  F1: { description: descriptions.f1, docsUrl: 'https://en.wikipedia.org/wiki/F-score' },
  TP: { description: descriptions.tp },
  FP: { description: descriptions.fp },
  TN: { description: descriptions.tn },
  FN: { description: descriptions.fn },
  'False Alarm Rate': { description: descriptions.falseAlarmRate, docsUrl: 'https://en.wikipedia.org/wiki/False_positive_rate' },
  'False Discovery Rate': { description: descriptions.falseDiscoveryRate, docsUrl: 'https://en.wikipedia.org/wiki/False_discovery_rate' },
  'Avg Confidence': { description: descriptions.avgConfidence },
  'Avg Accuracy': { description: descriptions.avgAccuracy },
  'Avg Weighted Score': { description: descriptions.avgWeightedScore },
  'Excluded Docs': { description: descriptions.excludedDocs },
  'Coverage Ratio': { description: descriptions.coverageRatio },
  'Page Level Accuracy': { description: descriptions.pageLevelAccuracy },
  'Split Accuracy With Order': { description: descriptions.splitAccuracyWithOrder },
  'Correctly Split With Order': { description: descriptions.correctlySplitWithOrder },
  'Split Accuracy Without Order': { description: descriptions.splitAccuracyWithoutOrder },
  'Correctly Split Without Order': { description: descriptions.correctlySplitWithoutOrder },
  'Correctly Classified Pages': { description: descriptions.correctlyClassifiedPages },
  'Total Pages': { description: descriptions.totalPages },
  'Total Splits': { description: descriptions.totalSplits },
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
      aria-label={intl.formatMessage(messages.ariaLabel, { metric })}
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
