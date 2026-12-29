// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The page's English, with a note for the translators. `make ui-i18n-extensions` copies these
 * into the web UI's catalog, where they are translated, and writes the translations into
 * ./i18n.generated.ts, which this bundle carries. Keep each value a string literal.
 */
import type { MessageDescriptor } from './i18n.generated';

export const messages = {
  title: {
    id: 'extensions.docsByStatus.page.title',
    defaultMessage: 'Sample: Document Status',
    description: 'Title of the page of the sample extension that charts how many documents are in each status.',
  },
  description: {
    id: 'extensions.docsByStatus.page.description',
    defaultMessage: 'Sample feature add-on · v{version} — live counts from the IDP tracking table',
    description:
      "Line under the title of the sample extension's page. {version} is the installed version of the extension, such as 0.2.10. A feature add-on is an extension.",
  },
  refresh: {
    id: 'extensions.docsByStatus.page.refresh',
    defaultMessage: 'Refresh',
    description: "Button at the top of the sample extension's page that counts the documents again.",
  },
  noEndpoint: {
    id: 'extensions.docsByStatus.page.noEndpoint',
    defaultMessage: 'No feature API endpoint configured.',
    description:
      "Error on the sample extension's page when the extension has no web address for its own API, so it cannot count the documents. A feature API is the extension's own API.",
  },
  windowAllTime: {
    id: 'extensions.docsByStatus.window.allTime',
    defaultMessage: 'All time',
    description: "Option of the period list on the sample extension's page, and the period shown under Window: every document, whatever its date.",
  },
  windowLast24Hours: {
    id: 'extensions.docsByStatus.window.last24Hours',
    defaultMessage: 'Last 24 hours',
    description: "Option of the period list on the sample extension's page: documents created in the last 24 hours.",
  },
  windowLast7Days: {
    id: 'extensions.docsByStatus.window.last7Days',
    defaultMessage: 'Last 7 days',
    description: "Option of the period list on the sample extension's page: documents created in the last 7 days.",
  },
  windowLast28Days: {
    id: 'extensions.docsByStatus.window.last28Days',
    defaultMessage: 'Last 28 days',
    description: "Option of the period list on the sample extension's page: documents created in the last 28 days.",
  },
  windowHours: {
    id: 'extensions.docsByStatus.window.hours',
    defaultMessage: '{count}h',
    description:
      "The period shown under Window on the sample extension's page, in hours, such as 24h for the last 24 hours. {count} is the number of hours. Use the language's short form for hours.",
  },
  windowDays: {
    id: 'extensions.docsByStatus.window.days',
    defaultMessage: '{count}d',
    description:
      "The period shown under Window on the sample extension's page, in days, such as 7d for the last 7 days. {count} is the number of days. Use the language's short form for days.",
  },
  windowWeeks: {
    id: 'extensions.docsByStatus.window.weeks',
    defaultMessage: '{count}w',
    description:
      "The period shown under Window on the sample extension's page, in weeks, such as 4w for the last 4 weeks. {count} is the number of weeks. Use the language's short form for weeks.",
  },
  total: {
    id: 'extensions.docsByStatus.summary.total',
    defaultMessage: 'Total',
    description: "Label on the sample extension's page of the number of documents counted in the chosen period.",
  },
  window: {
    id: 'extensions.docsByStatus.summary.window',
    defaultMessage: 'Window',
    description: "Label on the sample extension's page of the period the documents were counted over, such as All time or 24h.",
  },
  asOf: {
    id: 'extensions.docsByStatus.summary.asOf',
    defaultMessage: 'As of',
    description: "Label on the sample extension's page of the date and time the documents were counted.",
  },
  chartCount: {
    id: 'extensions.docsByStatus.chart.count',
    defaultMessage: 'Count',
    description: "Label in the popover of a slice of the pie chart on the sample extension's page: how many documents are in that status.",
  },
  chartShare: {
    id: 'extensions.docsByStatus.chart.share',
    defaultMessage: 'Share',
    description: "Label in the popover of a slice of the pie chart on the sample extension's page: the part of all documents that are in that status, as a percentage.",
  },
  chartSharePercent: {
    id: 'extensions.docsByStatus.chart.sharePercent',
    defaultMessage: '{percent}%',
    description: "The share of a slice of the pie chart on the sample extension's page. {percent} is the number, already formatted, such as 12.5.",
  },
  chartSegment: {
    id: 'extensions.docsByStatus.chart.segment',
    defaultMessage: '{count} ({percent}%)',
    description:
      "Text beside a slice of the pie chart on the sample extension's page. {count} is the number of documents in that status; {percent} is their share of all documents, already formatted, such as 40.",
  },
  chartAriaLabel: {
    id: 'extensions.docsByStatus.chart.ariaLabel',
    defaultMessage: 'Document status breakdown',
    description: "Name of the pie chart for screen readers on the sample extension's page: how many documents are in each status.",
  },
  chartEmpty: {
    id: 'extensions.docsByStatus.chart.empty',
    defaultMessage: 'No documents',
    description: "Text in the pie chart on the sample extension's page when no document was counted in the chosen period.",
  },
  statusNew: {
    id: 'extensions.docsByStatus.status.new',
    defaultMessage: 'NEW',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents in the status NEW, received and not yet queued. The English is the status code; write it as the web UI writes document statuses, in capitals.",
  },
  statusQueued: {
    id: 'extensions.docsByStatus.status.queued',
    defaultMessage: 'QUEUED',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents waiting in the queue to be processed. The English is the status code; use the same French as the Documents list for this status.",
  },
  statusRunning: {
    id: 'extensions.docsByStatus.status.running',
    defaultMessage: 'RUNNING',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents being processed. The English is the status code; use the same French as the Documents list for this status.",
  },
  statusOcr: {
    id: 'extensions.docsByStatus.status.ocr',
    defaultMessage: 'OCR',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents in the OCR step (text recognition). The English is the status code; use the same French as the Documents list for this status.",
  },
  statusClassifying: {
    id: 'extensions.docsByStatus.status.classifying',
    defaultMessage: 'CLASSIFYING',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents in the classification step. The English is the status code; use the same French as the Documents list for this status.",
  },
  statusExtracting: {
    id: 'extensions.docsByStatus.status.extracting',
    defaultMessage: 'EXTRACTING',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents in the extraction step. The English is the status code; use the same French as the Documents list for this status.",
  },
  statusPostprocessing: {
    id: 'extensions.docsByStatus.status.postprocessing',
    defaultMessage: 'POSTPROCESSING',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents in the postprocessing step. The English is the status code; use the same French as the Documents list for this status.",
  },
  statusCompleted: {
    id: 'extensions.docsByStatus.status.completed',
    defaultMessage: 'COMPLETED',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents whose processing completed. The English is the status code; use the same French as the Documents list for this status.",
  },
  statusFailed: {
    id: 'extensions.docsByStatus.status.failed',
    defaultMessage: 'FAILED',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents whose processing failed. The English is the status code; use the same French as the Documents list for this status.",
  },
  statusCancelled: {
    id: 'extensions.docsByStatus.status.cancelled',
    defaultMessage: 'CANCELLED',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents whose processing was cancelled. The English is the status code; write it as the web UI writes document statuses, in capitals.",
  },
  statusHitlPending: {
    id: 'extensions.docsByStatus.status.hitlPending',
    defaultMessage: 'HITL_PENDING',
    description:
      "Name of a slice of the pie chart on the sample extension's page: documents waiting for a human review. The English is the status code (HITL: human in the loop); write it as the web UI writes document statuses, in capitals.",
  },
} satisfies Record<string, MessageDescriptor>;
