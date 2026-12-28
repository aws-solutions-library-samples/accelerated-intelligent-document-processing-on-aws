// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/** The CSV files keep English headers and plain numbers, whatever language the page is in. */
import { describe, expect, it } from 'vitest';
import {
  buildCapacityPlanCsv,
  buildDocumentConfigsCsv,
  buildQuotaCsv,
  buildScheduleCsv,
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
  it('writes the token table with the headers the import reads', () => {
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

  it('writes totals as plain numbers and the tokens card with its unit', () => {
    const csv = buildCapacityPlanCsv({
      profile: 'default',
      versionDescription: undefined,
      versionActive: true,
      bedrockOcr: false,
      models: {},
      documentConfigs: [],
      timeSlots: [],
      summary: { maxLatency: '60', metrics: [{ label: 'Total Tokens', value: '', millions: 1.2345 }] },
      quotas: [
        {
          service: 's',
          category: 'Bedrock Models TPM',
          currentQuota: '1,000',
          requiredQuota: '1234567',
          statusText: 'x',
          modelId: MODEL.modelId,
        },
      ],
      aggregatedModels: [MODEL],
    });
    expect(csv).toContain('"Total Tokens","1.23M"');
    expect(csv).toContain('"us.amazon.nova-pro-v1:0","Extraction","1234567","1,000","Insufficient (120%)","-","API Required","N/A"');
  });

  it('writes the quota export with the same plain numbers', () => {
    const csv = buildQuotaCsv([], [{ label: 'Total Docs', value: '5' }], [{ hour: '9', documentType: 'Payslip', docsPerHour: '5' }]);
    expect(csv).toContain('Metric,Value\n"Total Docs","5"');
    expect(csv).toContain('"9:00","Payslip","5"');
  });
});
