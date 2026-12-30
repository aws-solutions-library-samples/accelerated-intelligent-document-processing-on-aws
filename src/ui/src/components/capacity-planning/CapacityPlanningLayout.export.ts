// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
/**
 * The CSV files the Capacity Planning page writes, and the shapes they are built from.
 *
 * Column headers, section headings and the words in the cells stay English on purpose, in every
 * language of the page: the files are read by other tools and people, and the import on this page
 * parses the same headers back. Numbers are written as en-US, as the page wrote them under English
 * before it showed other languages, so a file reads the same in every language and browser.
 * Nothing here is a message and nothing here formats for the screen.
 *
 * The constants that hold the files' words have camelCase names, not ALL_CAPS ones: the string-debt
 * gate skips every string in a `const ALL_CAPS` declaration, and these words reach users in the
 * files, so the gate counts them, as English by design (`scripts/ui_string_debt.json`).
 */

export interface DocumentConfig {
  type: string;
  avgPages: string | number;
  ocrTokens: string | number;
  classificationTokens: string | number;
  extractionTokens: string | number;
  summarizationTokens: string | number;
  assessmentTokens: string | number;
  ocrRequests?: string | number;
  classificationRequests?: string | number;
  extractionRequests?: string | number;
  assessmentRequests?: string | number;
  summarizationRequests?: string | number;
  index?: number;
}

export interface TimeSlot {
  hour: string;
  documentType: string;
  docsPerHour: string;
}

export interface CapacityMetric {
  label: string;
  value: string;
  /** Tokens per hour in millions, for the "Total Tokens" card; the value text is built from it. */
  millions?: number;
}

export interface QuotaRequirement {
  service: string;
  category: string;
  currentQuota: string;
  requiredQuota: string;
  statusText: string;
  modelId?: string;
  inferenceType?: string;
  modelDisplayName?: string;
  usedFor?: string;
  status?: string;
}

export interface AggregatedModelQuota {
  modelId: string;
  stepsUsed: string;
  steps: string[];
  totalRequiredTPM: number;
  totalRequiredRPM: number;
  currentQuotaTPM: string;
  currentQuotaRPM: string;
  needsIncreaseTPM: boolean;
  needsIncreaseRPM: boolean;
  utilizationTPM: number;
  utilizationRPM: number;
}

/** The labels of the three summary cards, as the calculator names them. */
export const metricLabels = { totalDocs: 'Total Docs', totalPages: 'Total Pages', totalTokens: 'Total Tokens' } as const;

/**
 * A number in a file as the page wrote it before it showed other languages (`toLocaleString()` under
 * English): grouped with commas, with `fractionDigits` decimals when given. The locale is fixed, so
 * a file reads the same whatever language the page is in or the browser's own language.
 */
export const fileNumber = (value: number, fractionDigits?: number): string =>
  value.toLocaleString(
    'en-US',
    fractionDigits === undefined ? undefined : { minimumFractionDigits: fractionDigits, maximumFractionDigits: fractionDigits },
  );

/** The text of a metric in a file: the value, or the millions of tokens with the "M" unit ("0M" for none). */
const metricText = (metric: CapacityMetric): string => {
  if (metric.millions === undefined) return metric.value;
  return metric.millions > 0 ? `${fileNumber(metric.millions, 2)}M` : '0M';
};

const notConfiguredText = 'Not configured';

export interface CapacityPlanExport {
  profile: string | undefined;
  versionDescription: string | undefined;
  versionActive: boolean;
  bedrockOcr: boolean;
  models: { ocr?: string; classification?: string; extraction?: string; assessment?: string; summarization?: string };
  documentConfigs: DocumentConfig[];
  timeSlots: TimeSlot[];
  /** Only set once the capacity was calculated. */
  summary: { maxLatency: string; metrics: CapacityMetric[] } | null;
  quotas: QuotaRequirement[];
  aggregatedModels: AggregatedModelQuota[];
}

const requiredText = (total: number): string => (total > 0 ? fileNumber(total) : '-');

export const buildCapacityPlanCsv = (plan: CapacityPlanExport): string => {
  let csvContent = '';

  // ===== HEADER SECTION =====
  csvContent += '==============================================\n';
  csvContent += 'CAPACITY PLANNING EXPORT\n';
  csvContent += '==============================================\n\n';

  csvContent += 'GENERAL INFORMATION\n';
  csvContent += '-------------------\n';
  csvContent += `Export Date:,${new Date().toISOString()}\n`;
  csvContent += 'Processing Mode:,Pipeline (Textract + Bedrock)\n';

  // Configuration profile information
  csvContent += `Configuration Profile:,${plan.profile || 'Not selected'}\n`;
  if (plan.versionDescription) {
    csvContent += `Version Description:,"${plan.versionDescription}"\n`;
  }
  csvContent += `Version Active:,${plan.versionActive ? 'Yes' : 'No'}\n`;
  csvContent += '\n';

  // ===== MODEL CONFIGURATION =====
  csvContent += 'MODEL CONFIGURATION\n';
  csvContent += '-------------------\n';
  csvContent += 'Processing Step,Model ID\n';
  if (plan.bedrockOcr) {
    csvContent += `OCR,"${plan.models.ocr || notConfiguredText}"\n`;
  } else {
    csvContent += `OCR,Textract (No model)\n`;
  }
  csvContent += `Classification,"${plan.models.classification || notConfiguredText}"\n`;
  csvContent += `Extraction,"${plan.models.extraction || notConfiguredText}"\n`;
  csvContent += `Assessment,"${plan.models.assessment || notConfiguredText}"\n`;
  csvContent += `Summarization,"${plan.models.summarization || notConfiguredText}"\n`;
  csvContent += '\n';

  // ===== EXPECTED TOKEN USAGE BY DOCUMENT TYPE =====
  csvContent += 'EXPECTED TOKEN USAGE BY DOCUMENT TYPE\n';
  csvContent += '--------------------------------------\n';
  csvContent += 'Document Type,Avg Pages/Doc,';
  if (plan.bedrockOcr) csvContent += 'OCR Tokens,';
  csvContent += 'Classification Tokens,Extraction Tokens,Assessment Tokens,Summarization Tokens\n';

  plan.documentConfigs.forEach((config) => {
    let row = `"${config.type}","${config.avgPages}",`;
    if (plan.bedrockOcr) row += `"${config.ocrTokens || '0'}",`;
    row += `"${config.classificationTokens || '0'}","${config.extractionTokens || '0'}","${config.assessmentTokens || '0'}","${
      config.summarizationTokens || '0'
    }"\n`;
    csvContent += row;
  });
  csvContent += '\n';

  // ===== PROCESSING SCHEDULE =====
  csvContent += 'PROCESSING SCHEDULE\n';
  csvContent += '-------------------\n';
  csvContent += 'Hour,Document Type,Documents Per Hour\n';
  plan.timeSlots.forEach((slot) => {
    csvContent += `"${slot.hour}:00","${slot.documentType}","${slot.docsPerHour}"\n`;
  });
  csvContent += '\n';

  // ===== CAPACITY REQUIREMENTS =====
  if (plan.summary) {
    csvContent += 'CAPACITY REQUIREMENTS SUMMARY\n';
    csvContent += '-----------------------------\n';
    csvContent += `Maximum Allowed Latency:,${plan.summary.maxLatency} minutes\n`;
    plan.summary.metrics.forEach((metric) => {
      csvContent += `"${metric.label}","${metricText(metric)}"\n`;
    });
    csvContent += '\n';
  }

  // ===== AGGREGATE QUOTA REQUIREMENTS (What to request in AWS) =====
  if (plan.quotas.length > 0) {
    if (plan.aggregatedModels.length > 0) {
      csvContent += 'AGGREGATE QUOTA REQUIREMENTS BY MODEL\n';
      csvContent += '======================================\n';
      csvContent += '*** Request these values in AWS Service Quotas ***\n';
      csvContent += '\n';
      csvContent += 'Model ID,Used For,Required TPM,Current TPM,TPM Status,Required RPM,Current RPM,RPM Status\n';

      plan.aggregatedModels.forEach((model) => {
        const tpmStatus = model.totalRequiredTPM > 0 ? (model.needsIncreaseTPM ? 'Insufficient' : 'Sufficient') : 'N/A';
        const rpmStatus = model.totalRequiredRPM > 0 ? (model.needsIncreaseRPM ? 'Insufficient' : 'Sufficient') : 'N/A';
        const tpmUtilization = model.utilizationTPM > 0 ? ` (${model.utilizationTPM}%)` : '';
        const rpmUtilization = model.utilizationRPM > 0 ? ` (${model.utilizationRPM}%)` : '';

        csvContent += `"${model.modelId}","${model.stepsUsed}","${requiredText(model.totalRequiredTPM)}","${model.currentQuotaTPM}","${tpmStatus}${tpmUtilization}","${requiredText(model.totalRequiredRPM)}","${model.currentQuotaRPM}","${rpmStatus}${rpmUtilization}"\n`;
      });
      csvContent += '\n';
    }

    // ===== DETAILED QUOTA REQUIREMENTS =====
    csvContent += 'DETAILED QUOTA REQUIREMENTS BY PROCESSING STEP\n';
    csvContent += '----------------------------------------------\n';
    csvContent += 'Model ID,Processing Step,Category,Current Quota,Required Quota,Status\n';
    plan.quotas.forEach((quota) => {
      const inferenceType = quota.inferenceType || quota.service.split('(')[0].trim();
      csvContent += `"${quota.modelId || ''}","${inferenceType}","${quota.category}","${quota.currentQuota}","${quota.requiredQuota}","${
        quota.statusText
      }"\n`;
    });
    csvContent += '\n';
  }

  // ===== FOOTER =====
  csvContent += '==============================================\n';
  csvContent += 'END OF CAPACITY PLANNING EXPORT\n';
  csvContent += '==============================================\n';
  return csvContent;
};

/** The Expected Token Usage table. Its header row is what the import on the page reads back. */
export const buildDocumentConfigsCsv = (documentConfigs: DocumentConfig[]): string => {
  let csvContent =
    'Document Type,Average Pages,OCR Tokens,Classification Tokens,Extraction Tokens,Assessment Tokens,Summarization Tokens\n';

  documentConfigs.forEach((config) => {
    const row = [
      `"${config.type || ''}"`,
      `"${config.avgPages || ''}"`, // Export actual pages, empty if not calculated
      `"${config.ocrTokens || ''}"`,
      `"${config.classificationTokens || ''}"`,
      `"${config.extractionTokens || ''}"`,
      `"${config.assessmentTokens || ''}"`,
      `"${config.summarizationTokens || ''}"`,
    ].join(',');
    csvContent += `${row}\n`;
  });
  return csvContent;
};

/** The Processing Schedule table. */
export const buildScheduleCsv = (timeSlots: TimeSlot[]): string => {
  let csvContent = 'Hour,Document Type,Docs Per Hour\n';

  timeSlots.forEach((slot) => {
    const hourDisplay = slot.hour ? `${String(slot.hour).padStart(2, '0')}:00` : '00:00';
    const row = [`"${hourDisplay}"`, `"${slot.documentType || ''}"`, `"${slot.docsPerHour || ''}"`].join(',');
    csvContent += `${row}\n`;
  });
  return csvContent;
};

/** The quota requirements with the capacity metrics and the schedule under them. */
export const buildQuotaCsv = (quotas: QuotaRequirement[], metrics: CapacityMetric[], timeSlots: TimeSlot[]): string => {
  let csvContent = 'Service,Category,Current Quota,Required Quota,Status\n';

  quotas.forEach((quota) => {
    const row = [
      `"${quota.service}"`,
      `"${quota.category}"`,
      `"${quota.currentQuota}"`,
      `"${quota.requiredQuota}"`,
      `"${quota.statusText}"`,
    ].join(',');
    csvContent += `${row}\n`;
  });

  // Add capacity metrics section
  csvContent += '\nCapacity Metrics\n';
  csvContent += 'Metric,Value\n';
  metrics.forEach((metric) => {
    csvContent += `"${metric.label}","${metricText(metric)}"\n`;
  });

  // Add processing schedule section
  csvContent += '\nProcessing Schedule\n';
  csvContent += 'Hour,Document Type,Docs Per Hour\n';
  timeSlots.forEach((slot) => {
    csvContent += `"${slot.hour}:00","${slot.documentType}","${slot.docsPerHour}"\n`;
  });
  return csvContent;
};

/** Hands `csvContent` to the browser as a download named `fileName`. */
export const downloadCsv = (csvContent: string, fileName: string): void => {
  const dataBlob = new Blob([csvContent], { type: 'text/csv' });
  const url = URL.createObjectURL(dataBlob);
  const link = document.createElement('a');
  link.href = url;
  link.download = fileName;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
};

/** The names the calculator gives the processing steps; the page shows each in the language chosen. */
export const stepNames = {
  ocr: 'OCR',
  classification: 'Classification',
  extraction: 'Extraction',
  assessment: 'Assessment',
  summarization: 'Summarization',
  evaluation: 'Evaluation',
  escalation: 'Escalation',
} as const;

/**
 * Words of a quota record that the page tests for or builds record text from. They are keys, not
 * display text: the calculator writes the same words, and the exported file keeps them.
 */
export const quotaText = {
  bedrockModels: 'Bedrock Models',
  otherServices: 'Other Services',
  bedrock: 'Bedrock',
  tokensPerMinute: 'Tokens per Minute',
  requestsPerMinute: 'Requests per Minute',
  apiRequired: 'API Required',
  checkConsole: '⚠️ Check AWS Console',
  warningSign: '⚠️',
  increaseNeeded: 'Increase Needed',
} as const;
