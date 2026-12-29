// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Container,
  Header,
  KeyValuePairs,
  PieChart,
  Select,
  SpaceBetween,
  Spinner,
} from '@cloudscape-design/components';

import { createText, defineMessages, type MessageDescriptor, type NoMessageValues, type Text } from './i18n.generated';
import type { FeatureContext } from './types';

const messages = defineMessages<{
  title: NoMessageValues;
  description: { readonly version: string | number };
  refresh: NoMessageValues;
  noEndpoint: NoMessageValues;
  windowAllTime: NoMessageValues;
  windowLast24Hours: NoMessageValues;
  windowLast7Days: NoMessageValues;
  windowLast28Days: NoMessageValues;
  windowHours: { readonly count: string | number };
  windowDays: { readonly count: string | number };
  windowWeeks: { readonly count: string | number };
  total: NoMessageValues;
  window: NoMessageValues;
  asOf: NoMessageValues;
  chartCount: NoMessageValues;
  chartShare: NoMessageValues;
  chartSharePercent: { readonly percent: string | number };
  chartSegment: { readonly count: string | number; readonly percent: string | number };
  chartAriaLabel: NoMessageValues;
  chartEmpty: NoMessageValues;
  statusNew: NoMessageValues;
  statusQueued: NoMessageValues;
  statusRunning: NoMessageValues;
  statusOcr: NoMessageValues;
  statusClassifying: NoMessageValues;
  statusExtracting: NoMessageValues;
  statusPostprocessing: NoMessageValues;
  statusCompleted: NoMessageValues;
  statusFailed: NoMessageValues;
  statusCancelled: NoMessageValues;
  statusHitlPending: NoMessageValues;
}>({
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
    defaultMessage: '{count, number} ({percent}%)',
    description:
      "Text beside a slice of the pie chart on the sample extension's page. {count} is the number of documents in that status, such as 12; {percent} is their share of all documents, already formatted, such as 40.",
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
});

interface CountsResponse {
  counts: Record<string, number>;
  total: number;
  window: string;
  asOf: string;
}

const WINDOW_OPTIONS: { value: string; label: MessageDescriptor<NoMessageValues> }[] = [
  { value: '', label: messages.windowAllTime },
  { value: '24h', label: messages.windowLast24Hours },
  { value: '7d', label: messages.windowLast7Days },
  { value: '28d', label: messages.windowLast28Days },
];

/** The statuses the feature API counts (`_CANONICAL_STATUSES` in ../../feature-api/handler.py). */
const STATUS_LABELS: Record<string, MessageDescriptor<NoMessageValues>> = {
  NEW: messages.statusNew,
  QUEUED: messages.statusQueued,
  RUNNING: messages.statusRunning,
  OCR: messages.statusOcr,
  CLASSIFYING: messages.statusClassifying,
  EXTRACTING: messages.statusExtracting,
  POSTPROCESSING: messages.statusPostprocessing,
  COMPLETED: messages.statusCompleted,
  FAILED: messages.statusFailed,
  CANCELLED: messages.statusCancelled,
  HITL_PENDING: messages.statusHitlPending,
};

const WINDOW_UNITS: Record<string, MessageDescriptor<{ readonly count: string | number }>> = {
  h: messages.windowHours,
  d: messages.windowDays,
  w: messages.windowWeeks,
};

/** The period the API answered for: "all", or `<n>h`, `<n>d`, `<n>w` as the request named it. */
function windowText(text: Text, window: string): string {
  if (window === 'all') return text.t(messages.windowAllTime);
  const match = /^(\d+)([hdw])$/.exec(window);
  return match ? text.t(WINDOW_UNITS[match[2]], { count: match[1] }) : window;
}

/** An error the page wrote, in the UI's language, or a server's text as it was sent. */
type PageError = { message: MessageDescriptor<NoMessageValues> } | { sent: string };

/**
 * Docs-by-status sample feature. Calls its own HTTP API (provided by
 * template.yaml), which queries the main stack's TrackingTable (via the
 * TypeDateIndex GSI, ItemType='document') and returns a {status -> count}
 * map. Rendered as a Cloudscape PieChart.
 */
const App: React.FC<FeatureContext> = ({
  featureApiEndpoint,
  getAuthToken,
  uiAccessAllowed,
  installedVersion,
  locale,
}) => {
  const text = useMemo(() => createText(locale), [locale]);
  const [window, setWindow] = useState<string>('');
  const [data, setData] = useState<CountsResponse | null>(null);
  const [error, setError] = useState<PageError | null>(null);
  const [loading, setLoading] = useState(false);

  const refresh = useCallback(async () => {
    if (!featureApiEndpoint) {
      setError({ message: messages.noEndpoint });
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const token = await getAuthToken();
      const qs = window ? `?window=${window}` : '';
      const resp = await fetch(`${featureApiEndpoint}/counts${qs}`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!resp.ok) {
        throw new Error(`${resp.status} ${resp.statusText}`);
      }
      setData((await resp.json()) as CountsResponse);
    } catch (e) {
      setError({ sent: e instanceof Error ? e.message : String(e) });
    } finally {
      setLoading(false);
    }
  }, [featureApiEndpoint, getAuthToken, window]);

  useEffect(() => {
    if (uiAccessAllowed) refresh();
  }, [refresh, uiAccessAllowed]);

  const pieData = useMemo(() => {
    if (!data) return [];
    return Object.entries(data.counts)
      .filter(([, n]) => n > 0)
      .map(([status, count]) => ({ title: STATUS_LABELS[status] ? text.t(STATUS_LABELS[status]) : status, value: count }));
  }, [data, text]);

  const windowOptions = WINDOW_OPTIONS.map((o) => ({ value: o.value, label: text.t(o.label) }));

  return (
    <Container
      header={
        <Header
          variant="h1"
          description={text.t(messages.description, { version: installedVersion })}
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              <Select
                selectedOption={windowOptions.find((o) => o.value === window) ?? windowOptions[0]}
                onChange={({ detail }) => setWindow(detail.selectedOption.value ?? '')}
                options={windowOptions}
              />
              <Button onClick={refresh} loading={loading} disabled={!uiAccessAllowed}>
                {text.t(messages.refresh)}
              </Button>
            </SpaceBetween>
          }
        >
          {text.t(messages.title)}
        </Header>
      }
    >
      <SpaceBetween size="l">
        {loading && !data && <Spinner />}
        {error && <Alert type="error">{'message' in error ? text.t(error.message) : error.sent}</Alert>}
        {data && (
          <>
            <KeyValuePairs
              columns={3}
              items={[
                { label: text.t(messages.total), value: text.number(data.total) },
                { label: text.t(messages.window), value: windowText(text, data.window) },
                { label: text.t(messages.asOf), value: text.date(data.asOf) },
              ]}
            />
            <Box padding="m">
              <PieChart
                data={pieData}
                detailPopoverContent={(datum, sum) => [
                  { key: text.t(messages.chartCount), value: text.number(datum.value) },
                  {
                    key: text.t(messages.chartShare),
                    value: text.t(messages.chartSharePercent, { percent: text.fixed((datum.value / sum) * 100, 1) }),
                  },
                ]}
                segmentDescription={(datum, sum) =>
                  text.t(messages.chartSegment, { count: datum.value, percent: text.fixed((datum.value / sum) * 100, 0) })
                }
                ariaLabel={text.t(messages.chartAriaLabel)}
                hideFilter
                empty={<Box>{text.t(messages.chartEmpty)}</Box>}
              />
            </Box>
          </>
        )}
      </SpaceBetween>
    </Container>
  );
};

export default App;
