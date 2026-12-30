// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import { useMemo } from 'react';
import type { AppLayoutProps, PaginationProps } from '@cloudscape-design/components';
import { defineMessages, useIntl, type IntlShape, type MessageDescriptor, type NoMessageValues } from 'react-intl';

/**
 * The AppLayout aria labels every page layout passes, declared here and not per layout so
 * the side navigation has one name across the app. Every one of them is set under every
 * locale: with no label of the app's own, the layout's landmarks would go unnamed in English.
 */
const appLayoutMessages = defineMessages<{
  navigation: NoMessageValues;
  navigationToggle: NoMessageValues;
  navigationClose: NoMessageValues;
  notifications: NoMessageValues;
  tools: NoMessageValues;
  toolsToggle: NoMessageValues;
  toolsClose: NoMessageValues;
}>({
  navigation: {
    id: 'appLayout.ariaLabels.navigation',
    defaultMessage: 'Side navigation',
    description: 'Screen-reader name of the side navigation landmark of every page.',
  },
  navigationToggle: {
    id: 'appLayout.ariaLabels.navigationToggle',
    defaultMessage: 'Open side navigation',
    description: 'Screen-reader label of the button that opens the side navigation.',
  },
  navigationClose: {
    id: 'appLayout.ariaLabels.navigationClose',
    defaultMessage: 'Close side navigation',
    description: 'Screen-reader label of the button that closes the side navigation.',
  },
  notifications: {
    id: 'appLayout.ariaLabels.notifications',
    defaultMessage: 'Notifications',
    description: 'Screen-reader name of the region at the top of every page that holds the flash messages.',
  },
  tools: {
    id: 'appLayout.ariaLabels.tools',
    defaultMessage: 'Help panel',
    description: 'Screen-reader name of the info panel on the right of a page.',
  },
  toolsToggle: {
    id: 'appLayout.ariaLabels.toolsToggle',
    defaultMessage: 'Open help panel',
    description: 'Screen-reader label of the button that opens the info panel.',
  },
  toolsClose: {
    id: 'appLayout.ariaLabels.toolsClose',
    defaultMessage: 'Close help panel',
    description: 'Screen-reader label of the button that closes the info panel.',
  },
});

/** The AppLayout aria labels in the UI's language: one object per locale, safe in a dependency list. */
export const useAppLayoutLabels = (): AppLayoutProps.Labels => {
  const intl = useIntl();
  return useMemo(
    () => ({
      navigation: intl.formatMessage(appLayoutMessages.navigation),
      navigationToggle: intl.formatMessage(appLayoutMessages.navigationToggle),
      navigationClose: intl.formatMessage(appLayoutMessages.navigationClose),
      notifications: intl.formatMessage(appLayoutMessages.notifications),
      tools: intl.formatMessage(appLayoutMessages.tools),
      toolsToggle: intl.formatMessage(appLayoutMessages.toolsToggle),
      toolsClose: intl.formatMessage(appLayoutMessages.toolsClose),
    }),
    [intl],
  );
};

/**
 * The Pagination aria labels every table passes. Set under every locale: Cloudscape's own
 * bundle has them in French but not under `en`, where the provider carries no messages.
 */
const paginationMessages = defineMessages<{
  next: NoMessageValues;
  previous: NoMessageValues;
  page: { readonly pageNumber: number };
}>({
  next: {
    id: 'common.pagination.next',
    defaultMessage: 'Next page',
    description: "Screen-reader label of the next-page button of a table's pagination.",
  },
  previous: {
    id: 'common.pagination.previous',
    defaultMessage: 'Previous page',
    description: "Screen-reader label of the previous-page button of a table's pagination.",
  },
  page: {
    id: 'common.pagination.page',
    defaultMessage: 'Page {pageNumber, number} of all pages',
    description: "Screen-reader label of a page button of a table's pagination. {pageNumber} is the page number.",
  },
});

/** The Pagination aria labels in the UI's language: one object per locale, safe in a dependency list. */
export const usePaginationLabels = (): PaginationProps.Labels => {
  const intl = useIntl();
  return useMemo(
    () => ({
      nextPageLabel: intl.formatMessage(paginationMessages.next),
      previousPageLabel: intl.formatMessage(paginationMessages.previous),
      pageLabel: (pageNumber: number): string => intl.formatMessage(paginationMessages.page, { pageNumber }),
    }),
    [intl],
  );
};

const labelSourceMessages = defineMessages<{
  draftMachine: NoMessageValues;
  reviewedHuman: NoMessageValues;
  synthetic: NoMessageValues;
  uploaded: NoMessageValues;
}>({
  draftMachine: {
    id: 'common.labels.labelSource.draftMachine',
    defaultMessage: 'Draft (machine)',
    description:
      'Badge in the Labels column of a test set’s documents (Test Studio, and the test set’s queue page): a model drafted the labels and nobody has reviewed them yet. Short.',
  },
  reviewedHuman: {
    id: 'common.labels.labelSource.reviewedHuman',
    defaultMessage: 'Reviewed',
    description: 'Badge in the Labels column of a test set’s documents: a person reviewed the labels. Short.',
  },
  synthetic: {
    id: 'common.labels.labelSource.synthetic',
    defaultMessage: 'Synthetic',
    description:
      'Badge in the Labels column of a test set’s documents: the document and its labels were generated (synthetic data). Short.',
  },
  uploaded: {
    id: 'common.labels.labelSource.uploaded',
    defaultMessage: 'Uploaded',
    description: 'Badge in the Labels column of a test set’s documents: the labels were uploaded with the document. Short.',
  },
});

/**
 * Shared label-provenance vocabulary. Machine-drafted labels must never render
 * like human-verified ones, so every surface that shows labels uses this map. Each
 * badge's label is a message, formatted where the badge renders.
 */
export const LABEL_SOURCE_BADGES: Record<string, { color: 'blue' | 'green' | 'grey' | 'severity-neutral'; label: MessageDescriptor }> = {
  'draft-machine': { color: 'blue', label: labelSourceMessages.draftMachine },
  'reviewed-human': { color: 'green', label: labelSourceMessages.reviewedHuman },
  synthetic: { color: 'grey', label: labelSourceMessages.synthetic },
  uploaded: { color: 'grey', label: labelSourceMessages.uploaded },
};

/** How a field value and the JSON panel are labelled, by where the values come from. */
export interface ValueSourceLabel {
  /** Before an unchanged value. */
  value: string;
  /** Before a value the user changed. */
  changed: string;
  /** The JSON tab's panel title. */
  panelTitle: string;
}

const valueSourceMessages = defineMessages<{
  predicted: NoMessageValues;
  groundTruth: NoMessageValues;
  yourValue: NoMessageValues;
  predictedPanel: NoMessageValues;
  groundTruthPanel: NoMessageValues;
}>({
  predicted: {
    id: 'common.labels.valueSource.predicted',
    defaultMessage: 'Predicted:',
    description:
      "Label before a field's value in the Visual Editor tab of the edit page's section editor, when the value is the model's prediction.",
  },
  groundTruth: {
    id: 'common.labels.valueSource.groundTruth',
    defaultMessage: 'Ground truth:',
    description:
      "Label before a field's value in the Visual Editor tab of the edit page's section editor, when the value is a test set's ground truth.",
  },
  yourValue: {
    id: 'common.labels.valueSource.yourValue',
    defaultMessage: 'Your value:',
    description:
      "Label before a field's value in the Visual Editor tab of the edit page's section editor, once the user has changed the value.",
  },
  predictedPanel: {
    id: 'common.labels.valueSource.predictedPanel',
    defaultMessage: 'Predicted Results',
    description:
      "Title of the values panel in the JSON Editor tab of the edit page's section editor, when the values are the model's predictions.",
  },
  groundTruthPanel: {
    id: 'common.labels.valueSource.groundTruthPanel',
    defaultMessage: 'Ground truth',
    description:
      "Title of the values panel in the JSON Editor tab of the edit page's section editor, when the values are a test set's ground truth.",
  },
});

/**
 * The value labels for a document's values: model predictions (no label source), or
 * test-set ground truth (any label source: draft, reviewed, synthetic or uploaded).
 */
export const valueSourceLabel = (intl: IntlShape, labelSource?: string | null): ValueSourceLabel =>
  labelSource
    ? {
        value: intl.formatMessage(valueSourceMessages.groundTruth),
        changed: intl.formatMessage(valueSourceMessages.yourValue),
        panelTitle: intl.formatMessage(valueSourceMessages.groundTruthPanel),
      }
    : {
        value: intl.formatMessage(valueSourceMessages.predicted),
        changed: intl.formatMessage(valueSourceMessages.yourValue),
        panelTitle: intl.formatMessage(valueSourceMessages.predictedPanel),
      };

/**
 * Labels named in more than one file. Process Changes is the edit screen's action that
 * applies the changes: the button, its confirmation, the banner and alert copy, and the
 * help panel all name it. Next alert is the control that moves the edit screen to the next
 * low-confidence field.
 */
export const sharedLabelMessages = defineMessages<{ processChanges: NoMessageValues; nextAlert: NoMessageValues }>({
  processChanges: {
    id: 'common.labels.processChanges',
    defaultMessage: 'Process Changes',
    description: "Name of the edit page's action that saves the changes and processes them.",
  },
  nextAlert: {
    id: 'common.labels.nextAlert',
    defaultMessage: 'Next alert',
    description: 'Button that moves to the next field with a confidence alert.',
  },
});

/** English, for its reader not translated yet (Test Studio's annotation-edit-flags.ts) and for the direct edit model's English reasons. */
export const PROCESS_CHANGES_LABEL = String(sharedLabelMessages.processChanges.defaultMessage);

/**
 * Opening a test set's ground truth for editing, the same on the Test Sets list and the
 * test set's page: both size the review first (ReviewEffortModal).
 */
export const editGroundTruthMessages = defineMessages<{ label: NoMessageValues }>({
  label: {
    id: 'common.labels.editGroundTruth',
    defaultMessage: 'Edit ground truth',
    description:
      'Action on Test Studio’s Test Sets list (Actions menu) and button on a test set’s page that opens the set’s ground truth for editing, after sizing the review. Short.',
  },
});
