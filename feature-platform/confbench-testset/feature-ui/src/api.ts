// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/** Typed client for the ConfBench Test Set feature API. */

import { defineMessages, WordedError, type NoMessageValues, type Text } from './i18n.generated';

const messages = defineMessages<{
  requestFailed: { readonly status: number };
  usdAmount: { readonly amount: string };
  usdLessThanCent: NoMessageValues;
  unitGb: { readonly size: string };
  unitMb: { readonly size: string };
  unitKb: { readonly size: string };
  unitB: { readonly size: number };
}>({
  requestFailed: {
    id: 'extensions.confbenchTestset.page.requestFailed',
    defaultMessage: 'Request failed with status {status}',
    description: "Error shown in the red alert on the Test Set - ConfBench extension's page when a call to its API fails and the server sent no error text. {status} is the HTTP status code, such as 500 or 403; keep it as it is.",
  },
  usdAmount: {
    id: 'extensions.confbenchTestset.summary.usdAmount',
    defaultMessage: '${amount}',
    description: "A price in US dollars on the Test Set - ConfBench extension's page. {amount} is the number already written with two decimals, such as 0.02. Write it the way the language writes dollar amounts.",
  },
  usdLessThanCent: {
    id: 'extensions.confbenchTestset.summary.usdLessThanCent',
    defaultMessage: '<$0.01',
    description: "A price in US dollars on the Test Set - ConfBench extension's page used when the amount is under one cent: less than 0.01 US dollars. Write it the way the language writes it.",
  },
  unitGb: {
    id: 'extensions.confbenchTestset.units.gb',
    defaultMessage: '{size} GB',
    description: "A size in gigabytes on the Test Set - ConfBench extension's page. {size} is the number already written, such as 32.71. Use the language's usual unit for 10^9 bytes.",
  },
  unitMb: {
    id: 'extensions.confbenchTestset.units.mb',
    defaultMessage: '{size} MB',
    description: "A size in megabytes on the Test Set - ConfBench extension's page. {size} is the number already written, such as 402.4. Use the language's usual unit for 10^6 bytes.",
  },
  unitKb: {
    id: 'extensions.confbenchTestset.units.kb',
    defaultMessage: '{size} KB',
    description: "A size in kilobytes on the Test Set - ConfBench extension's page. {size} is the number already written, such as 512. Use the language's usual unit for 10^3 bytes.",
  },
  unitB: {
    id: 'extensions.confbenchTestset.units.b',
    defaultMessage: '{size} B',
    description: "A size in bytes on the Test Set - ConfBench extension's page. {size} is the number, such as 640. Use the language's usual unit for one byte.",
  },
});

export interface Variant {
  name: string;
  files: number;
  bytes: number;
  note: string;
}

export interface Tier {
  id: string;
  label: string;
  summary: string;
  testSetId: string;
  variants: string[];
  files: number;
  bytes: number;
}

export interface VariantCatalog {
  source: string;
  totalFiles: number;
  totalBytes: number;
  variants: Variant[];
  tiers: Tier[];
  /** testSetId -> object count already in the host TestSet bucket. */
  deployed: Record<string, number>;
}

export interface IngestJob {
  jobId: string;
  testSetId: string;
  tier?: string;
  variants?: string[];
  jobStatus: 'STARTING' | 'RUNNING' | 'COMPLETED' | 'FAILED' | string;
  plannedFiles?: number;
  expectedBytes?: number;
  filesUploaded?: number;
  filesSkipped?: number;
  filesFailed?: number;
  filesInBucket?: number;
  createdAt?: string;
  updatedAt?: string;
  completedAt?: string;
  lastError?: string;
  reportKey?: string;
}

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.status = status;
    this.name = 'ApiError';
  }
}

type TokenFn = () => Promise<string>;

async function call<T>(
  endpoint: string,
  token: TokenFn,
  path: string,
  init?: RequestInit,
): Promise<T> {
  const authToken = await token();
  const resp = await fetch(`${endpoint.replace(/\/$/, '')}${path}`, {
    ...init,
    headers: {
      Authorization: `Bearer ${authToken}`,
      'Content-Type': 'application/json',
      ...(init?.headers ?? {}),
    },
  });
  const text = await resp.text();
  let body: unknown = null;
  try {
    body = text ? JSON.parse(text) : null;
  } catch {
    // Non-JSON body — surface the raw text below.
  }
  if (!resp.ok) {
    const sent =
      body && typeof body === 'object' && 'error' in body ? String((body as { error: unknown }).error) : text;
    // A server's error text stays as sent; only the page's own fallback is worded.
    if (!sent) throw new WordedError(messages.requestFailed, { status: resp.status });
    throw new ApiError(resp.status, sent);
  }
  return body as T;
}

export const getCatalog = (endpoint: string, token: TokenFn): Promise<VariantCatalog> =>
  call<VariantCatalog>(endpoint, token, '/variants');

export const listJobs = (endpoint: string, token: TokenFn): Promise<{ jobs: IngestJob[] }> =>
  call<{ jobs: IngestJob[] }>(endpoint, token, '/jobs');

export const getJob = (endpoint: string, token: TokenFn, jobId: string): Promise<{ job: IngestJob }> =>
  call<{ job: IngestJob }>(endpoint, token, `/jobs/${encodeURIComponent(jobId)}`);

export const startIngest = (
  endpoint: string,
  token: TokenFn,
  body: { tier?: string; variants?: string[] },
): Promise<IngestJob> =>
  call<IngestJob>(endpoint, token, '/ingest', {
    method: 'POST',
    body: JSON.stringify(body),
  });

export const deleteDataset = (
  endpoint: string,
  token: TokenFn,
  testSetId: string,
): Promise<{ testSetId: string; objectsDeleted: number }> =>
  call<{ testSetId: string; objectsDeleted: number }>(
    endpoint,
    token,
    `/dataset/${encodeURIComponent(testSetId)}`,
    { method: 'DELETE' },
  );

// ---------------------------------------------------------------------------
// Formatting helpers
// ---------------------------------------------------------------------------

/** Bytes in GB (two decimals), MB (one), KB (none) or B, in the UI's language — the units an admin reasons about here. */
export function formatBytes(text: Text, bytes: number): string {
  if (bytes >= 1e9) return text.t(messages.unitGb, { size: text.fixed(bytes / 1e9, 2) });
  if (bytes >= 1e6) return text.t(messages.unitMb, { size: text.fixed(bytes / 1e6, 1) });
  if (bytes >= 1e3) return text.t(messages.unitKb, { size: text.fixed(bytes / 1e3, 0) });
  return text.t(messages.unitB, { size: bytes });
}

/**
 * Monthly S3 Standard storage cost for a byte count.
 *
 * Deliberately approximate and labelled as such in the UI: $0.023/GB-month is
 * us-east-1 S3 Standard list price for the first 50 TB. Real cost varies by
 * region and by the host TestSet bucket's own lifecycle configuration (its
 * DataRetentionInDays expiry applies to ingested documents too). The point is
 * order-of-magnitude — "cents" vs "dollars a month" — before an admin commits
 * to 32.71 GB, not an invoice.
 */
export const S3_STANDARD_USD_PER_GB_MONTH = 0.023;

export function estimateMonthlyStorageUsd(bytes: number): number {
  return (bytes / 1e9) * S3_STANDARD_USD_PER_GB_MONTH;
}

export function formatUsd(text: Text, amount: number): string {
  if (amount < 0.01) return text.t(messages.usdLessThanCent);
  return text.t(messages.usdAmount, { amount: text.fixed(amount, 2) });
}
