// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The CSV files keep English headers, and numbers written as the page wrote them before it showed
 * other languages: grouped with commas (en-US), whatever language the page or the browser is in.
 */
import { describe, expect, it, vi } from 'vitest';
import {
  buildCapacityPlanCsv,
  buildDocumentConfigsCsv,
  buildQuotaCsv,
  buildScheduleCsv,
  fileNumber,
  type AggregatedModelQuota,
} from '../CapacityPlanningLayout.export';

const MODEL: AggregatedModelQuota = {
  modelId: 'us.amazon.nova-pro-v1:0',
  stepsUsed: 'Extraction',
  steps: ['Extraction'],
  totalRequiredTPM: 1234567,
  totalRequiredRPM: 0,
  currentQuotaTPM: '1,000',
  currentQuotaRPM: 'API Required',
  needsIncreaseTPM: true,
  needsIncreaseRPM: false,
  utilizationTPM: 120,
  utilizationRPM: 0,
};

describe('Capacity Planning CSV files', () => {
  it('writes the token table with its English headers', () => {
    const csv = buildDocumentConfigsCsv([
      {
        type: 'Payslip',
        avgPages: 2,
        ocrTokens: 1200,
        classificationTokens: 5,
        extractionTokens: 6,
        assessmentTokens: 7,
        summarizationTokens: 8,
      },
    ]);
    expect(csv.split('\n')[0]).toBe(
      'Document Type,Average Pages,OCR Tokens,Classification Tokens,Extraction Tokens,Assessment Tokens,Summarization Tokens',
    );
    expect(csv.split('\n')[1]).toBe('"Payslip","2","1200","5","6","7","8"');
  });

  it('writes the schedule with two-digit hours', () => {
    expect(buildScheduleCsv([{ hour: '9', documentType: 'Payslip', docsPerHour: '5' }])).toBe(
      'Hour,Document Type,Docs Per Hour\n"09:00","Payslip","5"\n',
    );
  });

  const plan = (millions: number) =>
    buildCapacityPlanCsv({
      profile: 'default',
      versionDescription: undefined,
      versionActive: true,
      bedrockOcr: false,
      models: {},
      documentConfigs: [],
      timeSlots: [],
      summary: { maxLatency: '60', metrics: [{ label: 'Total Tokens', value: '', millions }] },
      quotas: [
        {
          service: 's',
          category: 'Bedrock Models TPM',
          currentQuota: '1,000',
          requiredQuota: '1,234,567',
          statusText: 'x',
          modelId: MODEL.modelId,
        },
      ],
      aggregatedModels: [MODEL],
    });

  it('writes the required totals grouped as the calculator writes its own, and the tokens card with its unit', () => {
    const csv = plan(1.2345);
    expect(csv).toContain('"Total Tokens","1.23M"');
    expect(csv).toContain('"us.amazon.nova-pro-v1:0","Extraction","1,234,567","1,000","Insufficient (120%)","-","API Required","N/A"');
  });

  it('writes no tokens as 0M, and a large tokens figure grouped', () => {
    expect(plan(0)).toContain('"Total Tokens","0M"');
    expect(plan(1234.5)).toContain('"Total Tokens","1,234.50M"');
  });

  it('writes the same numbers whatever the browser language is', () => {
    const toLocaleString = vi.spyOn(Number.prototype, 'toLocaleString');
    try {
      // A browser whose own language groups otherwise: an unset locale would follow it.
      toLocaleString.mockImplementation(function (this: number, locales?: Intl.LocalesArgument, options?: Intl.NumberFormatOptions) {
        return new Intl.NumberFormat(locales ?? 'fr-CA', options).format(this.valueOf());
      });
      expect(plan(1.2345)).toContain('"Extraction","1,234,567","1,000"');
      expect(fileNumber(1234567)).toBe('1,234,567');
    } finally {
      toLocaleString.mockRestore();
    }
  });

  it('writes the metric and schedule rows of the quota export', () => {
    const csv = buildQuotaCsv([], [{ label: 'Total Docs', value: '5' }], [{ hour: '9', documentType: 'Payslip', docsPerHour: '5' }]);
    expect(csv).toContain('Metric,Value\n"Total Docs","5"');
    expect(csv).toContain('"9:00","Payslip","5"');
  });
});
