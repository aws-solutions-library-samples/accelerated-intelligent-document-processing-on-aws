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

import { createText, type MessageDescriptor, type Text } from './i18n.generated';
import { messages } from './messages';
import type { FeatureContext } from './types';

interface CountsResponse {
  counts: Record<string, number>;
  total: number;
  window: string;
  asOf: string;
}

const WINDOW_OPTIONS: { value: string; label: MessageDescriptor }[] = [
  { value: '', label: messages.windowAllTime },
  { value: '24h', label: messages.windowLast24Hours },
  { value: '7d', label: messages.windowLast7Days },
  { value: '28d', label: messages.windowLast28Days },
];

/** The statuses the feature API counts (`_CANONICAL_STATUSES` in ../../feature-api/handler.py). */
const STATUS_LABELS: Record<string, MessageDescriptor> = {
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

const WINDOW_UNITS: Record<string, MessageDescriptor> = {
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
type PageError = { message: MessageDescriptor } | { sent: string };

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
                { label: text.t(messages.total), value: String(data.total) },
                { label: text.t(messages.window), value: windowText(text, data.window) },
                { label: text.t(messages.asOf), value: text.date(data.asOf) },
              ]}
            />
            <Box padding="m">
              <PieChart
                data={pieData}
                detailPopoverContent={(datum, sum) => [
                  { key: text.t(messages.chartCount), value: datum.value },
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
