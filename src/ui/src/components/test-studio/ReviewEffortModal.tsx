// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * ReviewEffortModal — how much of this set a human must actually review. Sits
 * between draft labeling and annotation so the owner sizes the commitment before
 * a team enters the queue.
 *
 * Every number comes from estimateReviewEffort; nothing is computed client-side,
 * so the UI cannot drift from the backend's model. estimateConfidence drives the
 * trust banner, since a prior-derived figure otherwise looks measured.
 */

import React, { useState, useEffect, useCallback } from 'react';
import { defineMessages, FormattedMessage, useIntl, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';
import {
  Alert,
  Box,
  Button,
  ColumnLayout,
  ExpandableSection,
  Form,
  FormField,
  Header,
  Modal,
  Slider,
  SpaceBetween,
  Spinner,
  StatusIndicator,
  Table,
  Tiles,
} from '@cloudscape-design/components';
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts';
import { ConsoleLogger } from 'aws-amplify/utils';
import { generateClient } from '../../api/client-shim';
import { estimateReviewEffort } from '../../graphql/generated';
import { formatFixed, formatNumber, formatPercent, useFormatters } from '../../i18n/format';
import type { Locale } from '../../i18n/locales';

const client = generateClient();
const logger = new ConsoleLogger('ReviewEffortModal');

export type ReviewStrategy = 'worst-first' | 'everything' | 'accept-drafts';

interface CalibrationHealth {
  ece?: number | null;
  auroc?: number | null;
  binCoverage: number;
  totalObservations: number;
  degenerate: boolean;
  overconfident: boolean;
  undiscriminating: boolean;
  reliable: boolean;
}

interface BurndownPoint {
  docsReviewed: number;
  residualErrorPct: number;
  cutoff?: number | null;
}

interface ReliabilityBin {
  binStart: number;
  binEnd: number;
  observations: number;
  observedAccuracy?: number | null;
  blendedAccuracy?: number | null;
}

export interface ReviewEffortEstimate {
  testSetId: string;
  targetAccuracy: number;
  configVersion?: string | null;
  configVersionSource?: string | null;
  confidenceFingerprint?: string | null;
  confidenceFingerprintSource?: string | null;
  curveSource?: string | null;
  docsToReview: number;
  docsToReviewLow: number;
  docsToReviewHigh: number;
  totalDocs: number;
  sampledDocs?: number | null;
  inspectedDocs?: number | null;
  setDocs?: number | null;
  wholeSetInspected?: boolean | null;
  impliedCutoff?: number | null;
  residualError: number;
  baselineError: number;
  effortMinutes: number;
  effortMinutesPerDoc?: number | null;
  estimateConfidence: string;
  auditSampleSize: number;
  recommendReviewAll: boolean;
  calibration: CalibrationHealth;
  burndown: BurndownPoint[];
  reliabilityTable: ReliabilityBin[];
}

interface Props {
  visible: boolean;
  testSetId: string;
  configVersion?: string | null;
  onDismiss: () => void;
  /** Called with the chosen strategy and the estimate it was based on. */
  onContinue: (strategy: ReviewStrategy, estimate: ReviewEffortEstimate | null) => void;
  /** A fully labelled set: open its queue with the reviewed documents shown, to correct one. */
  onReviewDocuments: () => void;
}

type Count = { readonly count: number };
type SampleOf = { readonly inspected: number; readonly setDocs: number };
type SampleFirst = { readonly inspected: number };
type Config = { readonly config: string };

const messages = defineMessages<{
  reviewDocuments: NoMessageValues;
  effortMinutes: { readonly minutes: number };
  effortHours: { readonly hours: string };
  priorHeader: NoMessageValues;
  priorBody: NoMessageValues;
  partialHeader: NoMessageValues;
  partialBody: NoMessageValues;
  measuredHeader: NoMessageValues;
  measuredBody: NoMessageValues;
  unreliableHeader: NoMessageValues;
  unreliableBody: NoMessageValues;
  estimateEmpty: NoMessageValues;
  estimateFailed: NoMessageValues;
  curveRevision: Config;
  curveConfigFingerprint: Config;
  curveConfigMixedRevisions: Config;
  curveConfigPartial: Config;
  curveConfig: Config;
  curveAggregateConfig: Config;
  curveAggregateMixed: NoMessageValues;
  curveAggregate: NoMessageValues;
  descriptionFullyLabelled: { readonly testSetId: string };
  descriptionNoDraftsOf: { readonly testSetId: string } & SampleOf;
  descriptionNoDraftsFirst: { readonly testSetId: string } & SampleFirst;
  descriptionChoose: { readonly testSetId: string; readonly count: number };
  title: NoMessageValues;
  cancel: NoMessageValues;
  continue: NoMessageValues;
  nothingHeader: NoMessageValues;
  nothingBody: { readonly reviewDocuments: string };
  sampleHeader: NoMessageValues;
  sampleBodyOf: SampleOf;
  sampleBodyFirst: SampleFirst;
  calculating: NoMessageValues;
  degenerateHeader: NoMessageValues;
  degenerateBody: { readonly bins: number };
  overconfidentHeader: NoMessageValues;
  overconfidentBody: NoMessageValues;
  undiscriminatingHeader: NoMessageValues;
  undiscriminatingBody: NoMessageValues;
  undiscriminatingBodyAuroc: { readonly auroc: string; readonly coinFlip: string };
  strategyLabel: NoMessageValues;
  worstFirstLabel: NoMessageValues;
  worstFirstEstimate: { readonly count: number; readonly total: number; readonly low: number; readonly high: number };
  worstFirstDefault: NoMessageValues;
  everythingLabel: NoMessageValues;
  everythingEstimate: { readonly total: number; readonly effort: string };
  everythingDefault: NoMessageValues;
  acceptLabel: NoMessageValues;
  acceptEstimate: { readonly error: string };
  acceptDefault: NoMessageValues;
  reviewMetric: NoMessageValues;
  ofDocuments: Count;
  effortMetric: NoMessageValues;
  accuracyMetric: NoMessageValues;
  accuracyFrom: { readonly accuracy: string };
  auditMetric: NoMessageValues;
  auditNote: NoMessageValues;
  showMath: NoMessageValues;
  targetLabel: NoMessageValues;
  targetCutoff: { readonly cutoff: string };
  targetDefault: NoMessageValues;
  recalculate: { readonly target: string };
  burndownHeader: NoMessageValues;
  burndownDescription: NoMessageValues;
  xAxisLabel: NoMessageValues;
  yAxisLabel: NoMessageValues;
  tooltipSeries: NoMessageValues;
  tooltipLabel: Count;
  targetLine: Count;
  reliabilityHeader: NoMessageValues;
  observationsAcross: { readonly count: number; readonly bins: number };
  ece: { readonly value: string };
  auroc: { readonly value: string };
  sampledOf: SampleOf;
  sampledFirst: SampleFirst;
  sampledOfTotal: { readonly sampled: number; readonly total: number };
  noObservations: NoMessageValues;
  colConfidence: NoMessageValues;
  colObservations: NoMessageValues;
  colObserved: NoMessageValues;
  colBlended: NoMessageValues;
  reliable: NoMessageValues;
  notReliable: NoMessageValues;
}>({
  reviewDocuments: {
    id: 'testStudio.reviewEffort.reviewDocuments',
    defaultMessage: "Review the set's documents",
    description:
      'Primary button of the Set up team annotation dialog when every document already carries ground truth: opens the queue with the reviewed documents shown.',
  },
  effortMinutes: {
    id: 'testStudio.reviewEffort.effortMinutes',
    defaultMessage: '≈{minutes, number} min',
    description:
      'Estimated review effort under an hour, in the Set up team annotation dialog. {minutes} is a whole number of minutes. Short.',
  },
  effortHours: {
    id: 'testStudio.reviewEffort.effortHours',
    defaultMessage: '≈{hours} hrs',
    description:
      'Estimated review effort of an hour or more, in the Set up team annotation dialog. {hours} is a formatted number of hours. Short.',
  },
  priorHeader: {
    id: 'testStudio.reviewEffort.priorHeader',
    defaultMessage: 'Rough estimate — nothing measured on this set yet',
    description: 'Header of the trust notice of the Set up team annotation dialog when the estimate rests on a generic curve.',
  },
  priorBody: {
    id: 'testStudio.reviewEffort.priorBody',
    defaultMessage:
      'Based on a generic cross-set confidence curve. It self-corrects as your team reviews, and as scoring runs measure the high-confidence range that review never opens.',
    description: 'Body of the trust notice of the Set up team annotation dialog when the estimate rests on a generic curve.',
  },
  partialHeader: {
    id: 'testStudio.reviewEffort.partialHeader',
    defaultMessage: 'Partly measured',
    description: 'Header of the trust notice of the Set up team annotation dialog when part of the set has been observed.',
  },
  partialBody: {
    id: 'testStudio.reviewEffort.partialBody',
    defaultMessage:
      'Some of this set has been observed, but thin bins are still blended toward a prior. The range will tighten as more documents are reviewed or scored.',
    description:
      'Body of the trust notice of the Set up team annotation dialog when part of the set has been observed. A bin is one confidence range of the measured curve; a prior is the generic curve used before measurements.',
  },
  measuredHeader: {
    id: 'testStudio.reviewEffort.measuredHeader',
    defaultMessage: 'Measured on this set',
    description: 'Header of the trust notice of the Set up team annotation dialog when the estimate is measured on this set.',
  },
  measuredBody: {
    id: 'testStudio.reviewEffort.measuredBody',
    defaultMessage: 'Derived from observed confidence-vs-accuracy on these documents under this configuration profile.',
    description: 'Body of the trust notice of the Set up team annotation dialog when the estimate is measured on this set.',
  },
  unreliableHeader: {
    id: 'testStudio.reviewEffort.unreliableHeader',
    defaultMessage: 'Confidence is not reliable on this set',
    description: 'Header of the trust notice of the Set up team annotation dialog when confidence cannot rank correctness.',
  },
  unreliableBody: {
    id: 'testStudio.reviewEffort.unreliableBody',
    defaultMessage:
      'Confidence cannot be trusted to rank correctness here, so a small worst-first sample is not defensible. Reviewing everything is the honest option.',
    description: 'Body of the trust notice of the Set up team annotation dialog when confidence cannot rank correctness.',
  },
  estimateEmpty: {
    id: 'testStudio.reviewEffort.estimateEmpty',
    defaultMessage: 'The review estimate could not be calculated for this test set.',
    description: 'Error in the Set up team annotation dialog when the server returned no estimate.',
  },
  estimateFailed: {
    id: 'testStudio.reviewEffort.estimateFailed',
    defaultMessage: 'Failed to calculate the review estimate. Please try again.',
    description: 'Error in the Set up team annotation dialog when the estimate request failed.',
  },
  curveRevision: {
    id: 'testStudio.reviewEffort.curveRevision',
    defaultMessage: 'Curve measured for configuration "{config}" at its current model and assessment settings.',
    description:
      'Note in the Set up team annotation dialog on which confidence curve the estimate rests. {config} is the name of a configuration profile.',
  },
  curveConfigFingerprint: {
    id: 'testStudio.reviewEffort.curveConfigFingerprint',
    defaultMessage:
      'No observations yet for the current model and assessment settings of "{config}" — using its curve pooled across earlier revisions, which may reflect different confidence semantics.',
    description:
      'Note in the Set up team annotation dialog on which confidence curve the estimate rests. {config} is the name of a configuration profile; a revision is a saved version of it.',
  },
  curveConfigMixedRevisions: {
    id: 'testStudio.reviewEffort.curveConfigMixedRevisions',
    defaultMessage:
      'This set\'s labels were drafted under several revisions of "{config}" with different model or assessment settings — using the profile\'s pooled curve.',
    description:
      'Note in the Set up team annotation dialog on which confidence curve the estimate rests. {config} is the name of a configuration profile; a revision is a saved version of it.',
  },
  curveConfigPartial: {
    id: 'testStudio.reviewEffort.curveConfigPartial',
    defaultMessage:
      'Some of this set\'s labels were drafted before revision tracking existed, so their model and assessment settings are unknown — using the curve of "{config}" pooled across its revisions.',
    description:
      'Note in the Set up team annotation dialog on which confidence curve the estimate rests. {config} is the name of a configuration profile; a revision is a saved version of it.',
  },
  curveConfig: {
    id: 'testStudio.reviewEffort.curveConfig',
    defaultMessage: 'Curve measured for configuration "{config}" (pooled across its revisions).',
    description:
      'Note in the Set up team annotation dialog on which confidence curve the estimate rests. {config} is the name of a configuration profile; a revision is a saved version of it.',
  },
  curveAggregateConfig: {
    id: 'testStudio.reviewEffort.curveAggregateConfig',
    defaultMessage:
      'No curve measured yet for configuration "{config}" — using this set\'s combined curve across every configuration it has been labeled or scored under.',
    description:
      'Note in the Set up team annotation dialog on which confidence curve the estimate rests. {config} is the name of a configuration profile.',
  },
  curveAggregateMixed: {
    id: 'testStudio.reviewEffort.curveAggregateMixed',
    defaultMessage:
      "This set's labels were drafted under several configurations, so no single configuration curve applies — using its combined curve.",
    description: 'Note in the Set up team annotation dialog on which confidence curve the estimate rests.',
  },
  curveAggregate: {
    id: 'testStudio.reviewEffort.curveAggregate',
    defaultMessage: "Using this set's combined curve; no configuration is associated with its labels.",
    description: 'Note in the Set up team annotation dialog on which confidence curve the estimate rests.',
  },
  descriptionFullyLabelled: {
    id: 'testStudio.reviewEffort.descriptionFullyLabelled',
    defaultMessage: '{testSetId} · no documents with draft labels',
    description:
      "Description under the Set up team annotation dialog's title when every document carries ground truth. {testSetId} is the test set's id.",
  },
  descriptionNoDraftsOf: {
    id: 'testStudio.reviewEffort.descriptionNoDraftsOf',
    defaultMessage:
      '{testSetId} · no draft labels among {inspected, plural, one {#} other {#}} of {setDocs, plural, one {# document} other {# documents}} sampled',
    description:
      "Description under the Set up team annotation dialog's title when the sample held no draft labels. {testSetId} is the test set's id; {inspected} is the number of documents read, a plural so that a translation can agree its words with it (the English is the same in both branches); {setDocs} is the set's size.",
  },
  descriptionNoDraftsFirst: {
    id: 'testStudio.reviewEffort.descriptionNoDraftsFirst',
    defaultMessage: '{testSetId} · no draft labels among the first {inspected, plural, one {# document} other {# documents}} sampled',
    description:
      "Description under the Set up team annotation dialog's title when the sample held no draft labels and the set's size is not known beyond it. {testSetId} is the test set's id; {inspected} is the number of documents read.",
  },
  descriptionChoose: {
    id: 'testStudio.reviewEffort.descriptionChoose',
    defaultMessage: '{testSetId} · {count, plural, one {# document} other {# documents}} with draft labels · choose how much to review',
    description:
      "Description under the Set up team annotation dialog's title. {testSetId} is the test set's id; {count} is the number of documents with draft labels.",
  },
  title: {
    id: 'testStudio.reviewEffort.title',
    defaultMessage: 'Set up team annotation',
    description: 'Title of the dialog that sizes how much of a test set a team reviews before annotation starts.',
  },
  cancel: {
    id: 'testStudio.reviewEffort.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the Set up team annotation dialog.',
  },
  continue: {
    id: 'testStudio.reviewEffort.continue',
    defaultMessage: 'Continue to annotation',
    description: 'Primary button of the Set up team annotation dialog: opens the annotation queue with the chosen strategy.',
  },
  nothingHeader: {
    id: 'testStudio.reviewEffort.nothingHeader',
    defaultMessage: 'Nothing to review',
    description: 'Header of the notice in the Set up team annotation dialog when every document already carries ground truth.',
  },
  nothingBody: {
    id: 'testStudio.reviewEffort.nothingBody',
    defaultMessage:
      "Every document in this set already carries ground truth, so there are no draft labels to check. Run a test to score a configuration against it, or add documents and generate draft labels for those. Labels can still be corrected one document at a time: choose {reviewDocuments} and open a document's Edit.",
    description:
      "Body of the notice in the Set up team annotation dialog when every document already carries ground truth. {reviewDocuments} is the name of the dialog's button \"Review the set's documents\"; Edit names the queue's row action.",
  },
  sampleHeader: {
    id: 'testStudio.reviewEffort.sampleHeader',
    defaultMessage: 'No draft labels in the sample',
    description:
      'Header of the notice in the Set up team annotation dialog when the documents read hold no draft labels but others were not read.',
  },
  sampleBodyOf: {
    id: 'testStudio.reviewEffort.sampleBodyOf',
    defaultMessage:
      'The estimate read {inspected, number} of {setDocs, plural, one {# document} other {# documents}} of this set and every one already carries ground truth, so it finds nothing to review. The documents outside the sample were not read; continue to the annotation queue to see them all.',
    description:
      "Body of the notice in the Set up team annotation dialog when the sample holds no draft labels. {inspected} is the number of documents read; {setDocs} is the set's size.",
  },
  sampleBodyFirst: {
    id: 'testStudio.reviewEffort.sampleBodyFirst',
    defaultMessage:
      'The estimate read the first {inspected, plural, one {# document} other {# documents}} of this set and every one already carries ground truth, so it finds nothing to review. The documents outside the sample were not read; continue to the annotation queue to see them all.',
    description:
      "Body of the notice in the Set up team annotation dialog when the sample holds no draft labels and the set's size is not known beyond it. {inspected} is the number of documents read.",
  },
  calculating: {
    id: 'testStudio.reviewEffort.calculating',
    defaultMessage: 'Calculating review effort…',
    description: 'Progress text beside a spinner in the Set up team annotation dialog while the estimate loads.',
  },
  degenerateHeader: {
    id: 'testStudio.reviewEffort.degenerateHeader',
    defaultMessage: 'Confidence barely varies across this set',
    description: 'Header of a warning in the Set up team annotation dialog.',
  },
  degenerateBody: {
    id: 'testStudio.reviewEffort.degenerateBody',
    defaultMessage:
      '{bins, plural, one {Only # of 10 confidence bins carry observations} other {Only # of 10 confidence bins carry observations}}, so ranking documents worst-first is close to arbitrary. Reviewing everything is the safer choice.',
    description:
      'Body of a warning in the Set up team annotation dialog. {bins} is how many of the 10 confidence ranges (bins) of the curve have measurements, a plural so that a translation can agree its words with it (the English is the same in both branches).',
  },
  overconfidentHeader: {
    id: 'testStudio.reviewEffort.overconfidentHeader',
    defaultMessage: 'Model is overconfident on this set',
    description: 'Header of a warning in the Set up team annotation dialog.',
  },
  overconfidentBody: {
    id: 'testStudio.reviewEffort.overconfidentBody',
    defaultMessage:
      'Errors are landing in the high-confidence range that worst-first review never opens, so a small sample would miss them. The audit sample below is the only check on that zone.',
    description: 'Body of a warning in the Set up team annotation dialog. "Audit sample" names the figure of that name below it.',
  },
  undiscriminatingHeader: {
    id: 'testStudio.reviewEffort.undiscriminatingHeader',
    defaultMessage: 'Confidence does not identify the errors on this set',
    description: 'Header of a warning in the Set up team annotation dialog.',
  },
  undiscriminatingBody: {
    id: 'testStudio.reviewEffort.undiscriminatingBody',
    defaultMessage:
      'Confidence ranks correctness no better than chance, so reviewing the documents with the most confidence alerts would find no more errors than reviewing at random. Review everything, or change the confidence model for this configuration profile and re-score.',
    description: 'Body of a warning in the Set up team annotation dialog, when no AUROC figure is known.',
  },
  undiscriminatingBodyAuroc: {
    id: 'testStudio.reviewEffort.undiscriminatingBodyAuroc',
    defaultMessage:
      'Confidence ranks correctness no better than chance (AUROC {auroc}, where {coinFlip} is a coin flip), so reviewing the documents with the most confidence alerts would find no more errors than reviewing at random. Review everything, or change the confidence model for this configuration profile and re-score.',
    description:
      'Body of a warning in the Set up team annotation dialog. AUROC is a statistic name (keep it); {auroc} is its formatted value; {coinFlip} is the formatted value 0.5.',
  },
  strategyLabel: {
    id: 'testStudio.reviewEffort.strategyLabel',
    defaultMessage: 'How much should annotators review?',
    description: 'Label of the review strategy choice in the Set up team annotation dialog.',
  },
  worstFirstLabel: {
    id: 'testStudio.reviewEffort.worstFirstLabel',
    defaultMessage: 'Review the documents with the most confidence alerts',
    description: 'Label of the worst-first review strategy in the Set up team annotation dialog.',
  },
  worstFirstEstimate: {
    id: 'testStudio.reviewEffort.worstFirstEstimate',
    defaultMessage:
      'Focus effort where the model is least sure — about {count, number} of {total, plural, one {# document} other {# documents}} ({low, number}–{high, number}). Highest accuracy gain per hour.',
    description:
      'Description of the worst-first strategy in the Set up team annotation dialog. {count} is the estimated number of documents to review, of {total}; {low} and {high} are the range.',
  },
  worstFirstDefault: {
    id: 'testStudio.reviewEffort.worstFirstDefault',
    defaultMessage: 'Focus human effort where the model is least sure. Highest accuracy gain per hour.',
    description: 'Description of the worst-first strategy in the Set up team annotation dialog before the estimate has loaded.',
  },
  everythingLabel: {
    id: 'testStudio.reviewEffort.everythingLabel',
    defaultMessage: 'Review everything',
    description: 'Label of the review-everything strategy in the Set up team annotation dialog.',
  },
  everythingEstimate: {
    id: 'testStudio.reviewEffort.everythingEstimate',
    defaultMessage:
      '{total, plural, one {The # document gets human eyes ({effort}).} other {All # documents get human eyes ({effort}).}} Highest confidence in the result; most effort.',
    description:
      'Description of the review-everything strategy in the Set up team annotation dialog. {total} is the number of documents; {effort} is the estimated effort, such as "≈2.5 hrs".',
  },
  everythingDefault: {
    id: 'testStudio.reviewEffort.everythingDefault',
    defaultMessage: 'Every document gets human eyes. Highest confidence in the result; most effort.',
    description: 'Description of the review-everything strategy in the Set up team annotation dialog before the estimate has loaded.',
  },
  acceptLabel: {
    id: 'testStudio.reviewEffort.acceptLabel',
    defaultMessage: 'Accept machine labels as-is',
    description: 'Label of the strategy that skips review, in the Set up team annotation dialog.',
  },
  acceptEstimate: {
    id: 'testStudio.reviewEffort.acceptEstimate',
    defaultMessage: 'No human review. Leaves an estimated {error} of fields wrong, unreviewed. Fastest; lowest trust.',
    description:
      'Description of the strategy that skips review, in the Set up team annotation dialog. {error} is the estimated share of wrong fields, a formatted percentage.',
  },
  acceptDefault: {
    id: 'testStudio.reviewEffort.acceptDefault',
    defaultMessage: 'No human review — use the draft labels directly. Fastest; lowest trust.',
    description: 'Description of the strategy that skips review before the estimate has loaded.',
  },
  reviewMetric: {
    id: 'testStudio.reviewEffort.reviewMetric',
    defaultMessage: 'Review',
    description: 'Label of the figure in the Set up team annotation dialog: how many documents to review. Short.',
  },
  ofDocuments: {
    id: 'testStudio.reviewEffort.ofDocuments',
    defaultMessage: 'of {count, plural, one {# document} other {# documents}}',
    description:
      'Note under the Review figure (a number of documents) in the Set up team annotation dialog. {count} is the number of documents with draft labels.',
  },
  effortMetric: {
    id: 'testStudio.reviewEffort.effortMetric',
    defaultMessage: 'Est. effort',
    description: 'Label of the estimated review effort figure in the Set up team annotation dialog. Short.',
  },
  accuracyMetric: {
    id: 'testStudio.reviewEffort.accuracyMetric',
    defaultMessage: 'Est. accuracy after',
    description: 'Label of the figure in the Set up team annotation dialog: estimated label accuracy after the review. Short.',
  },
  accuracyFrom: {
    id: 'testStudio.reviewEffort.accuracyFrom',
    defaultMessage: 'from {accuracy} now',
    description: 'Note under the Est. accuracy after figure. {accuracy} is the current estimated accuracy, a formatted percentage.',
  },
  auditMetric: {
    id: 'testStudio.reviewEffort.auditMetric',
    defaultMessage: 'Audit sample',
    description: 'Label of the figure in the Set up team annotation dialog: how many accepted documents are spot-checked. Short.',
  },
  auditNote: {
    id: 'testStudio.reviewEffort.auditNote',
    defaultMessage: 'spot-check of accepted docs',
    description: 'Note under the Audit sample figure in the Set up team annotation dialog.',
  },
  showMath: {
    id: 'testStudio.reviewEffort.showMath',
    defaultMessage: 'Show the math — target a specific label accuracy',
    description:
      'Header of the expandable section of the Set up team annotation dialog with the target, the burndown chart and the reliability table.',
  },
  targetLabel: {
    id: 'testStudio.reviewEffort.targetLabel',
    defaultMessage: 'Target label accuracy',
    description: 'Label of the target accuracy slider in the Set up team annotation dialog.',
  },
  targetCutoff: {
    id: 'testStudio.reviewEffort.targetCutoff',
    defaultMessage: 'Implied confidence cutoff ≈{cutoff} — documents below this get reviewed.',
    description: 'Help text of the target accuracy slider. {cutoff} is a formatted confidence value between 0 and 1.',
  },
  targetDefault: {
    id: 'testStudio.reviewEffort.targetDefault',
    defaultMessage: 'Documents with the most confidence alerts are reviewed first, until the target is met.',
    description: 'Help text of the target accuracy slider when no cutoff is known.',
  },
  recalculate: {
    id: 'testStudio.reviewEffort.recalculate',
    defaultMessage: 'Recalculate at {target}',
    description: 'Button that recalculates the estimate for the chosen target. {target} is the target accuracy, a formatted percentage.',
  },
  burndownHeader: {
    id: 'testStudio.reviewEffort.burndownHeader',
    defaultMessage: 'Error burndown',
    description: 'Heading of the chart in the Set up team annotation dialog of the remaining error as documents are reviewed.',
  },
  burndownDescription: {
    id: 'testStudio.reviewEffort.burndownDescription',
    defaultMessage: 'Remaining error as more documents are reviewed, worst-first.',
    description: 'Description of the Error burndown chart.',
  },
  xAxisLabel: {
    id: 'testStudio.reviewEffort.xAxisLabel',
    defaultMessage: 'documents reviewed',
    description: 'Label of the horizontal axis of the Error burndown chart. Short.',
  },
  yAxisLabel: {
    id: 'testStudio.reviewEffort.yAxisLabel',
    defaultMessage: 'est. error %',
    description: 'Label of the vertical axis of the Error burndown chart: estimated remaining error in percent. Short.',
  },
  tooltipSeries: {
    id: 'testStudio.reviewEffort.tooltipSeries',
    defaultMessage: 'Est. remaining error',
    description: 'Name of the plotted value in the Error burndown chart tooltip. Short.',
  },
  tooltipLabel: {
    id: 'testStudio.reviewEffort.tooltipLabel',
    defaultMessage: '{count, plural, one {# document reviewed} other {# documents reviewed}}',
    description: 'Heading of the Error burndown chart tooltip. {count} is the number of documents reviewed at that point.',
  },
  targetLine: {
    id: 'testStudio.reviewEffort.targetLine',
    defaultMessage: '{count, plural, one {# doc → target} other {# docs → target}}',
    description:
      'Label of the line on the Error burndown chart at the review depth that meets the target. {count} is that number of documents. Very short.',
  },
  reliabilityHeader: {
    id: 'testStudio.reviewEffort.reliabilityHeader',
    defaultMessage: 'Reliability table — the measured curve',
    description: 'Heading of the table of confidence ranges and their observed accuracy in the Set up team annotation dialog.',
  },
  observationsAcross: {
    id: 'testStudio.reviewEffort.observationsAcross',
    defaultMessage: '{count, plural, one {# observation} other {# observations}} across {bins, number} of 10 bins',
    description:
      'First fact under the Reliability table heading. {count} is the number of measurements; {bins} is how many of the 10 confidence ranges (bins) have one. Further facts follow, separated by " · ".',
  },
  ece: {
    id: 'testStudio.reviewEffort.ece',
    defaultMessage: 'ECE {value}',
    description:
      'A fact under the Reliability table heading. ECE (expected calibration error) is a statistic name; {value} is its formatted value.',
  },
  auroc: {
    id: 'testStudio.reviewEffort.auroc',
    defaultMessage: 'AUROC {value}',
    description: 'A fact under the Reliability table heading. AUROC is a statistic name; {value} is its formatted value.',
  },
  sampledOf: {
    id: 'testStudio.reviewEffort.sampledOf',
    defaultMessage: 'sampled {inspected, plural, one {#} other {#}} of {setDocs, plural, one {# document} other {# documents}}',
    description:
      "A fact under the Reliability table heading. {inspected} is the number of documents read, a plural so that a translation can agree its words with it (the English is the same in both branches); {setDocs} is the set's size.",
  },
  sampledFirst: {
    id: 'testStudio.reviewEffort.sampledFirst',
    defaultMessage: 'sampled the first {inspected, plural, one {# document} other {# documents}}',
    description:
      "A fact under the Reliability table heading, when the set's size is not known beyond the sample. {inspected} is the number of documents read.",
  },
  sampledOfTotal: {
    id: 'testStudio.reviewEffort.sampledOfTotal',
    defaultMessage: 'sampled {sampled, plural, one {#} other {#}} of {total, plural, one {# document} other {# documents}}',
    description:
      'A fact under the Reliability table heading. {sampled} is the number of documents sampled, a plural so that a translation can agree its words with it (the English is the same in both branches); {total} the number with draft labels.',
  },
  noObservations: {
    id: 'testStudio.reviewEffort.noObservations',
    defaultMessage: 'No observations recorded yet.',
    description: 'Empty state of the Reliability table.',
  },
  colConfidence: {
    id: 'testStudio.reviewEffort.colConfidence',
    defaultMessage: 'Confidence',
    description: 'Column header of the Reliability table: a confidence range. Short.',
  },
  colObservations: {
    id: 'testStudio.reviewEffort.colObservations',
    defaultMessage: 'Observations',
    description: 'Column header of the Reliability table: number of measurements in the range. Short.',
  },
  colObserved: {
    id: 'testStudio.reviewEffort.colObserved',
    defaultMessage: 'Observed accuracy',
    description: 'Column header of the Reliability table: accuracy measured in the range. Short.',
  },
  colBlended: {
    id: 'testStudio.reviewEffort.colBlended',
    defaultMessage: 'Used in estimate',
    description: 'Column header of the Reliability table: the accuracy the estimate uses for the range. Short.',
  },
  reliable: {
    id: 'testStudio.reviewEffort.reliable',
    defaultMessage: 'Confidence is reliable enough to rank documents on this set.',
    description: 'Status at the foot of the Show the math section when confidence can rank documents.',
  },
  notReliable: {
    id: 'testStudio.reviewEffort.notReliable',
    defaultMessage: 'Confidence is not yet reliable enough to rank documents on this set.',
    description: 'Status at the foot of the Show the math section when confidence cannot yet rank documents.',
  },
});

const DEFAULT_TARGET = 99;

// Users see these two, so neither has an ALL-CAPS name, which the string-debt gate would skip; it counts no punctuation.
/** Shown for a figure that has no value: punctuation, not text. */
const noValue = '—';
/** Joins the facts under the Reliability table heading. */
const factSeparator = ' · ';

const formatEffort = (minutes: number, locale: Locale, intl: IntlShape): string => {
  if (!Number.isFinite(minutes) || minutes <= 0) return noValue;
  if (minutes < 60) return intl.formatMessage(messages.effortMinutes, { minutes: Math.round(minutes) });
  return intl.formatMessage(messages.effortHours, { hours: formatFixed(minutes / 60, locale, minutes < 600 ? 1 : 0) });
};

/**
 * Cost of reviewing every document.
 *
 * Uses the backend's per-document figure when present. The fallback divides
 * effortMinutes by docsToReview, which overstates it — effortMinutes also covers
 * the audit sample, and reviewing everything leaves nothing to audit.
 */
const effortForAll = (e: ReviewEffortEstimate): number =>
  e.effortMinutesPerDoc != null && e.effortMinutesPerDoc > 0
    ? e.effortMinutesPerDoc * e.totalDocs
    : (e.effortMinutes / Math.max(e.docsToReview + e.auditSampleSize, 1)) * e.totalDocs;

const pct = (fraction: number | null | undefined, locale: Locale): string =>
  fraction === null || fraction === undefined || !Number.isFinite(fraction)
    ? noValue
    : formatPercent(fraction, locale, { fractionDigits: 1 });

/** A percentage the UI holds as a number of percent (the slider, the chart), shown as it was: `99.5%`, `40%`. */
const percentOf = (value: number, locale: Locale, maxDigits: number): string =>
  formatPercent(value / 100, locale, { fractionDigits: { minimum: 0, maximum: maxDigits } });

/** Per-estimateConfidence copy for how much the number should be trusted. */
const CONFIDENCE_COPY: Record<string, { type: 'info' | 'warning' | 'success'; header: MessageDescriptor; body: MessageDescriptor }> = {
  prior: { type: 'warning', header: messages.priorHeader, body: messages.priorBody },
  'partially-measured': { type: 'info', header: messages.partialHeader, body: messages.partialBody },
  measured: { type: 'success', header: messages.measuredHeader, body: messages.measuredBody },
  unreliable: { type: 'warning', header: messages.unreliableHeader, body: messages.unreliableBody },
};

/** Why there is no estimate, worded at render. */
type EstimateError = 'empty' | 'failed';

const ReviewEffortModal = ({ visible, testSetId, configVersion, onDismiss, onContinue, onReviewDocuments }: Props): React.JSX.Element => {
  const intl = useIntl();
  const { locale } = useFormatters();
  const [strategy, setStrategy] = useState<ReviewStrategy>('worst-first');
  const [target, setTarget] = useState(DEFAULT_TARGET);
  const [estimate, setEstimate] = useState<ReviewEffortEstimate | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  // Distinct from "still loading" and from an error: a successful estimate over a
  // set with no draft labels left to review.
  const nothingToReview = Boolean(estimate) && (estimate?.totalDocs ?? 0) === 0;
  // An empty estimate is a fact about the whole set only when the sample covered
  // it. The estimate reads a capped, time-bounded sample and scales it, so a sample
  // that happened to hold only ground truth scales to zero while documents outside
  // it were never read: that state must neither claim the set is fully labelled nor
  // block the way to the queue, which lists every document.
  // Decided by the backend from the listing, not from inspectedDocs against setDocs:
  // setDocs rests on a stored counter that can be stale or absent.
  const sampleWasPartial = estimate?.wholeSetInspected === false;
  // "200 of 500", or "the first 200" when the set's size is not known beyond the
  // sample: each sentence that names the sample has both forms.
  const inspected = estimate?.inspectedDocs ?? 0;
  const sampleSetDocs =
    estimate?.setDocs != null && estimate?.inspectedDocs != null && estimate.setDocs > estimate.inspectedDocs ? estimate.setDocs : null;
  const setIsFullyLabelled = nothingToReview && !sampleWasPartial;

  const [error, setError] = useState<EstimateError | null>(null);

  const load = useCallback(
    async (targetAccuracy: number) => {
      if (!testSetId) return;
      setIsLoading(true);
      setError(null);
      try {
        const response = await client.graphql({
          query: estimateReviewEffort,
          variables: { testSetId, targetAccuracy, configVersion: configVersion ?? undefined },
        });
        const data = response.data?.estimateReviewEffort as ReviewEffortEstimate | null;
        if (!data) {
          setError('empty');
          return;
        }
        setEstimate(data);
        // The backend owns the call on when a worst-first sample is indefensible.
        if (data.recommendReviewAll) setStrategy('everything');
      } catch (err) {
        logger.error('Error estimating review effort:', err);
        setError('failed');
      } finally {
        setIsLoading(false);
      }
    },
    [testSetId, configVersion],
  );

  useEffect(() => {
    if (visible) load(DEFAULT_TARGET);
  }, [visible, load]);

  const reviewCount =
    strategy === 'everything' ? (estimate?.totalDocs ?? 0) : strategy === 'accept-drafts' ? 0 : (estimate?.docsToReview ?? 0);

  const banner = CONFIDENCE_COPY[estimate?.estimateConfidence ?? ''] ?? null;
  const reviewDocuments = intl.formatMessage(messages.reviewDocuments);

  // Which curve the numbers rest on. An "aggregate" curve served for a known
  // configuration blends every configuration this set was ever scored or reviewed
  // under, which estimateConfidence alone cannot reveal (it is genuinely measured).
  const curveNote = (() => {
    if (!estimate) return null;
    const config = estimate.configVersion;
    if (estimate.curveSource === 'revision' && config) {
      return intl.formatMessage(messages.curveRevision, { config });
    }
    if (estimate.curveSource === 'config' && config && estimate.confidenceFingerprint) {
      return intl.formatMessage(messages.curveConfigFingerprint, { config });
    }
    if (estimate.curveSource === 'config' && config && estimate.confidenceFingerprintSource === 'mixed-revisions') {
      return intl.formatMessage(messages.curveConfigMixedRevisions, { config });
    }
    if (estimate.curveSource === 'config' && config && estimate.confidenceFingerprintSource === 'partial') {
      return intl.formatMessage(messages.curveConfigPartial, { config });
    }
    if (estimate.curveSource === 'config' && config) {
      return intl.formatMessage(messages.curveConfig, { config });
    }
    if (estimate.curveSource === 'aggregate' && config) {
      return intl.formatMessage(messages.curveAggregateConfig, { config });
    }
    if (estimate.curveSource === 'aggregate' && estimate.configVersionSource === 'mixed') {
      return intl.formatMessage(messages.curveAggregateMixed);
    }
    if (estimate.curveSource === 'aggregate') {
      return intl.formatMessage(messages.curveAggregate);
    }
    return null;
  })();

  const chartData = (estimate?.burndown ?? []).map((p) => ({
    docs: p.docsReviewed,
    error: Number((p.residualErrorPct ?? 0).toFixed(2)),
  }));

  // The facts under the Reliability table heading, each a phrase of its own.
  const reliabilityFacts = estimate
    ? [
        intl.formatMessage(messages.observationsAcross, {
          count: estimate.calibration.totalObservations,
          bins: estimate.calibration.binCoverage,
        }),
        estimate.calibration.ece !== null && estimate.calibration.ece !== undefined
          ? intl.formatMessage(messages.ece, { value: formatFixed(estimate.calibration.ece, locale, 3) })
          : null,
        estimate.calibration.auroc !== null && estimate.calibration.auroc !== undefined
          ? intl.formatMessage(messages.auroc, { value: formatFixed(estimate.calibration.auroc, locale, 3) })
          : null,
        sampleWasPartial
          ? sampleSetDocs !== null
            ? intl.formatMessage(messages.sampledOf, { inspected, setDocs: sampleSetDocs })
            : intl.formatMessage(messages.sampledFirst, { inspected })
          : estimate.sampledDocs !== null && estimate.sampledDocs !== undefined && estimate.sampledDocs < estimate.totalDocs
            ? intl.formatMessage(messages.sampledOfTotal, { sampled: estimate.sampledDocs, total: estimate.totalDocs })
            : null,
      ].filter((fact): fact is string => fact !== null)
    : [];

  return (
    <Modal
      visible={visible}
      onDismiss={onDismiss}
      header={
        <Header
          variant="h2"
          description={
            !estimate
              ? testSetId
              : setIsFullyLabelled
                ? intl.formatMessage(messages.descriptionFullyLabelled, { testSetId })
                : nothingToReview
                  ? sampleSetDocs !== null
                    ? intl.formatMessage(messages.descriptionNoDraftsOf, { testSetId, inspected, setDocs: sampleSetDocs })
                    : intl.formatMessage(messages.descriptionNoDraftsFirst, { testSetId, inspected })
                  : intl.formatMessage(messages.descriptionChoose, { testSetId, count: estimate.totalDocs })
          }
        >
          <FormattedMessage {...messages.title} />
        </Header>
      }
      size="large"
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={onDismiss}>
              <FormattedMessage {...messages.cancel} />
            </Button>
            {/* A fully labelled set has no review to size, but its labels can still be
                corrected: the way on is to its documents, not a disabled Continue. */}
            {setIsFullyLabelled ? (
              <Button variant="primary" onClick={onReviewDocuments} disabled={isLoading}>
                {reviewDocuments}
              </Button>
            ) : (
              <Button variant="primary" onClick={() => onContinue(strategy, estimate)} disabled={isLoading}>
                <FormattedMessage {...messages.continue} />
              </Button>
            )}
          </SpaceBetween>
        </Box>
      }
    >
      <Form>
        <SpaceBetween size="l">
          {error && (
            <Alert type="error">
              <FormattedMessage {...(error === 'empty' ? messages.estimateEmpty : messages.estimateFailed)} />
            </Alert>
          )}

          {/* Every document already carries ground truth, so there is no review to
              size. Without this the dialog priced three strategies over nothing —
              "about 0 of 0 documents (0–0)", "Est. effort —", "Audit sample 0" —
              with Continue still enabled, next to a screen saying the set was fully
              labelled. Say the one true thing instead. */}
          {setIsFullyLabelled && !isLoading && !error && (
            <Alert type="success" header={intl.formatMessage(messages.nothingHeader)}>
              <FormattedMessage {...messages.nothingBody} values={{ reviewDocuments }} />
            </Alert>
          )}
          {nothingToReview && sampleWasPartial && !isLoading && !error && (
            <Alert type="info" header={intl.formatMessage(messages.sampleHeader)}>
              {sampleSetDocs !== null ? (
                <FormattedMessage {...messages.sampleBodyOf} values={{ inspected, setDocs: sampleSetDocs }} />
              ) : (
                <FormattedMessage {...messages.sampleBodyFirst} values={{ inspected }} />
              )}
            </Alert>
          )}

          {isLoading && !estimate && (
            <Box textAlign="center" padding="l">
              <Spinner /> <FormattedMessage {...messages.calculating} />
            </Box>
          )}

          {/* With nothing to review there is no estimate to qualify or price: the
              trust banner, the strategies and the math would all describe zero
              documents beside the alert saying so. */}
          {!nothingToReview && (
            <>
              {banner && (
                <Alert type={banner.type} header={intl.formatMessage(banner.header)}>
                  <FormattedMessage {...banner.body} />
                </Alert>
              )}
              {curveNote && (
                <Box variant="small" color="text-body-secondary">
                  {curveNote}
                </Box>
              )}

              {estimate?.calibration?.degenerate && (
                <Alert type="warning" header={intl.formatMessage(messages.degenerateHeader)}>
                  <FormattedMessage {...messages.degenerateBody} values={{ bins: estimate.calibration.binCoverage }} />
                </Alert>
              )}

              {estimate?.calibration?.overconfident && (
                <Alert type="warning" header={intl.formatMessage(messages.overconfidentHeader)}>
                  <FormattedMessage {...messages.overconfidentBody} />
                </Alert>
              )}

              {estimate?.calibration?.undiscriminating && (
                <Alert type="warning" header={intl.formatMessage(messages.undiscriminatingHeader)}>
                  {estimate.calibration.auroc !== null && estimate.calibration.auroc !== undefined ? (
                    <FormattedMessage
                      {...messages.undiscriminatingBodyAuroc}
                      values={{ auroc: formatFixed(estimate.calibration.auroc, locale, 2), coinFlip: formatFixed(0.5, locale, 1) }}
                    />
                  ) : (
                    <FormattedMessage {...messages.undiscriminatingBody} />
                  )}
                </Alert>
              )}

              <FormField label={intl.formatMessage(messages.strategyLabel)}>
                <Tiles
                  value={strategy}
                  onChange={({ detail }) => setStrategy(detail.value as ReviewStrategy)}
                  items={[
                    {
                      value: 'worst-first',
                      label: intl.formatMessage(messages.worstFirstLabel),
                      description: estimate
                        ? intl.formatMessage(messages.worstFirstEstimate, {
                            count: estimate.docsToReview,
                            total: estimate.totalDocs,
                            low: estimate.docsToReviewLow,
                            high: estimate.docsToReviewHigh,
                          })
                        : intl.formatMessage(messages.worstFirstDefault),
                      disabled: estimate?.recommendReviewAll === true,
                    },
                    {
                      value: 'everything',
                      label: intl.formatMessage(messages.everythingLabel),
                      description: estimate
                        ? intl.formatMessage(messages.everythingEstimate, {
                            total: estimate.totalDocs,
                            effort: formatEffort(effortForAll(estimate), locale, intl),
                          })
                        : intl.formatMessage(messages.everythingDefault),
                    },
                    {
                      value: 'accept-drafts',
                      label: intl.formatMessage(messages.acceptLabel),
                      description: estimate
                        ? intl.formatMessage(messages.acceptEstimate, { error: pct(estimate.baselineError, locale) })
                        : intl.formatMessage(messages.acceptDefault),
                    },
                  ]}
                />
              </FormField>

              {estimate && strategy !== 'accept-drafts' && (
                <ColumnLayout columns={4} variant="text-grid">
                  <div>
                    <Box variant="awsui-key-label">
                      <FormattedMessage {...messages.reviewMetric} />
                    </Box>
                    <Box fontSize="display-l" fontWeight="bold" color="text-status-info">
                      {formatNumber(reviewCount, locale)}
                    </Box>
                    <Box fontSize="body-s" color="text-body-secondary">
                      <FormattedMessage {...messages.ofDocuments} values={{ count: estimate.totalDocs }} />
                    </Box>
                  </div>
                  <div>
                    <Box variant="awsui-key-label">
                      <FormattedMessage {...messages.effortMetric} />
                    </Box>
                    <Box fontSize="heading-l">
                      {formatEffort(strategy === 'everything' ? effortForAll(estimate) : estimate.effortMinutes, locale, intl)}
                    </Box>
                  </div>
                  <div>
                    <Box variant="awsui-key-label">
                      <FormattedMessage {...messages.accuracyMetric} />
                    </Box>
                    <Box fontSize="heading-l">{pct(1 - (strategy === 'everything' ? 0 : estimate.residualError), locale)}</Box>
                    <Box fontSize="body-s" color="text-body-secondary">
                      <FormattedMessage {...messages.accuracyFrom} values={{ accuracy: pct(1 - estimate.baselineError, locale) }} />
                    </Box>
                  </div>
                  <div>
                    <Box variant="awsui-key-label">
                      <FormattedMessage {...messages.auditMetric} />
                    </Box>
                    <Box fontSize="heading-l">{formatNumber(estimate.auditSampleSize, locale)}</Box>
                    <Box fontSize="body-s" color="text-body-secondary">
                      <FormattedMessage {...messages.auditNote} />
                    </Box>
                  </div>
                </ColumnLayout>
              )}

              {estimate && (
                <ExpandableSection headerText={intl.formatMessage(messages.showMath)}>
                  <SpaceBetween size="l">
                    <FormField
                      label={intl.formatMessage(messages.targetLabel)}
                      description={
                        estimate.impliedCutoff !== null && estimate.impliedCutoff !== undefined
                          ? intl.formatMessage(messages.targetCutoff, { cutoff: formatFixed(estimate.impliedCutoff, locale, 2) })
                          : intl.formatMessage(messages.targetDefault)
                      }
                    >
                      <SpaceBetween size="xs">
                        <Slider
                          value={target}
                          onChange={({ detail }) => setTarget(detail.value)}
                          min={90}
                          max={100}
                          step={0.5}
                          valueFormatter={(v) => percentOf(v, locale, 1)}
                          referenceValues={[95]}
                        />
                        <Button onClick={() => load(target)} loading={isLoading} iconName="refresh">
                          <FormattedMessage {...messages.recalculate} values={{ target: percentOf(target, locale, 1) }} />
                        </Button>
                      </SpaceBetween>
                    </FormField>

                    {chartData.length > 1 && (
                      <div>
                        <Box variant="awsui-key-label">
                          <FormattedMessage {...messages.burndownHeader} />
                        </Box>
                        <Box fontSize="body-s" color="text-body-secondary" padding={{ bottom: 's' }}>
                          <FormattedMessage {...messages.burndownDescription} />
                        </Box>
                        <div style={{ height: 220 }}>
                          <ResponsiveContainer width="100%" height="100%">
                            <LineChart data={chartData} margin={{ top: 10, right: 20, left: 10, bottom: 20 }}>
                              <CartesianGrid strokeDasharray="3 3" />
                              {/* Numeric, not categorical: past MAX_BURNDOWN_POINTS the server sends evenly spaced
                                  review depths plus the target depth, so a category axis would draw unequal gaps
                                  as equal ones. */}
                              <XAxis
                                dataKey="docs"
                                type="number"
                                domain={[0, 'dataMax']}
                                allowDecimals={false}
                                tickFormatter={(value: number) => formatNumber(value, locale)}
                                label={{ value: intl.formatMessage(messages.xAxisLabel), position: 'insideBottom', offset: -10 }}
                              />
                              <YAxis
                                tickFormatter={(value: number) => formatNumber(value, locale)}
                                label={{
                                  value: intl.formatMessage(messages.yAxisLabel),
                                  angle: -90,
                                  position: 'insideLeft',
                                  style: { textAnchor: 'middle' },
                                }}
                              />
                              <Tooltip
                                formatter={(value) => [percentOf(Number(value), locale, 2), intl.formatMessage(messages.tooltipSeries)]}
                                labelFormatter={(label) => intl.formatMessage(messages.tooltipLabel, { count: Number(label) })}
                              />
                              <ReferenceLine
                                x={estimate.docsToReview}
                                stroke="#b8860b"
                                strokeDasharray="4 4"
                                label={{
                                  value: intl.formatMessage(messages.targetLine, { count: estimate.docsToReview }),
                                  fontSize: 11,
                                  position: 'top',
                                }}
                              />
                              {/* Linear: the residual falls in straight segments between the plotted depths, so
                                  straight lines draw it exactly where a smoothing curve would bend it. */}
                              <Line type="linear" dataKey="error" stroke="#0073bb" strokeWidth={2} dot={false} />
                            </LineChart>
                          </ResponsiveContainer>
                        </div>
                      </div>
                    )}

                    <div>
                      <Box variant="awsui-key-label">
                        <FormattedMessage {...messages.reliabilityHeader} />
                      </Box>
                      <Box fontSize="body-s" color="text-body-secondary" padding={{ bottom: 's' }}>
                        {reliabilityFacts.join(factSeparator)}
                      </Box>
                      <Table
                        variant="embedded"
                        items={estimate.reliabilityTable.filter((b) => b.observations > 0)}
                        empty={
                          <Box textAlign="center">
                            <FormattedMessage {...messages.noObservations} />
                          </Box>
                        }
                        columnDefinitions={[
                          {
                            id: 'bin',
                            header: intl.formatMessage(messages.colConfidence),
                            cell: (b: ReliabilityBin) => `${formatFixed(b.binStart, locale, 1)}–${formatFixed(b.binEnd, locale, 1)}`,
                          },
                          {
                            id: 'n',
                            header: intl.formatMessage(messages.colObservations),
                            cell: (b: ReliabilityBin) => formatNumber(b.observations, locale),
                          },
                          {
                            id: 'observed',
                            header: intl.formatMessage(messages.colObserved),
                            cell: (b: ReliabilityBin) => pct(b.observedAccuracy, locale),
                          },
                          {
                            id: 'blended',
                            header: intl.formatMessage(messages.colBlended),
                            cell: (b: ReliabilityBin) => pct(b.blendedAccuracy, locale),
                          },
                        ]}
                      />
                    </div>

                    <StatusIndicator type={estimate.calibration.reliable ? 'success' : 'warning'}>
                      <FormattedMessage {...(estimate.calibration.reliable ? messages.reliable : messages.notReliable)} />
                    </StatusIndicator>
                  </SpaceBetween>
                </ExpandableSection>
              )}
            </>
          )}
        </SpaceBetween>
      </Form>
    </Modal>
  );
};

export default ReviewEffortModal;
