// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { describe, expect, it } from 'vitest';
import { createIntl } from 'react-intl';
import {
  blueprintService,
  blueprintServiceName,
  blueprintServicesFromMetering,
  isBlueprintMeteringKey,
  isBlueprintModeFlagPath,
  usesAwsBlueprints,
} from '../blueprint-mode';

describe('usesAwsBlueprints', () => {
  describe.each(['use_aws_blueprints', 'use_bda'])('reading %s alone', (key) => {
    it.each([true, 'true', 'True', ' yes ', 'on', '1', 't', 'y', 1])('reads %j as Blueprint mode', (value) => {
      expect(usesAwsBlueprints({ [key]: value })).toBe(true);
    });

    // "false" is truthy as a string, which is the round-trip shape that a plain
    // truthiness test gets wrong.
    it.each([false, 'false', 'False', 'no', 'off', '0', 0, 'maybe', ''])('reads %j as Pipeline mode', (value) => {
      expect(usesAwsBlueprints({ [key]: value })).toBe(false);
    });
  });

  it('reads use_aws_blueprints before use_bda, in both directions', () => {
    expect(usesAwsBlueprints({ use_aws_blueprints: true, use_bda: false })).toBe(true);
    expect(usesAwsBlueprints({ use_aws_blueprints: false, use_bda: true })).toBe(false);
    expect(usesAwsBlueprints({ use_aws_blueprints: 'false', use_bda: true })).toBe(false);
  });

  it('falls back to use_bda when use_aws_blueprints is absent or null', () => {
    expect(usesAwsBlueprints({ use_bda: true })).toBe(true);
    expect(usesAwsBlueprints({ use_aws_blueprints: null, use_bda: true })).toBe(true);
    expect(usesAwsBlueprints({ use_aws_blueprints: undefined, use_bda: 'true' })).toBe(true);
  });

  it('reads a missing configuration as Pipeline mode', () => {
    expect(usesAwsBlueprints(null)).toBe(false);
    expect(usesAwsBlueprints(undefined)).toBe(false);
    expect(usesAwsBlueprints({})).toBe(false);
  });

  it('does not read an inherited member as the flag', () => {
    const inherited = Object.create({ use_aws_blueprints: true }) as Record<string, unknown>;
    expect(usesAwsBlueprints(inherited)).toBe(false);
  });
});

describe('isBlueprintModeFlagPath', () => {
  it('recognises the flag under its current and its earlier name only', () => {
    expect(isBlueprintModeFlagPath('use_aws_blueprints')).toBe(true);
    expect(isBlueprintModeFlagPath('use_bda')).toBe(true);
    expect(isBlueprintModeFlagPath('blueprint_service')).toBe(false);
    expect(isBlueprintModeFlagPath('extraction.use_bda')).toBe(false);
  });
});

describe('blueprintService', () => {
  it('defaults to Amazon Bedrock Data Automation', () => {
    expect(blueprintService(null)).toBe('bedrock-data-automation');
    expect(blueprintService({})).toBe('bedrock-data-automation');
    expect(blueprintService({ blueprint_service: '' })).toBe('bedrock-data-automation');
    expect(blueprintService({ blueprint_service: 'something-else' })).toBe('bedrock-data-automation');
  });

  it.each(['textract-insights', 'Textract_Insights', ' textract '])('reads %j as Amazon Textract Insights', (value) => {
    expect(blueprintService({ blueprint_service: value })).toBe('textract-insights');
  });

  it.each(['bedrock-data-automation', 'bda', 'Bedrock'])('reads %j as Amazon Bedrock Data Automation', (value) => {
    expect(blueprintService({ blueprint_service: value })).toBe('bedrock-data-automation');
  });

  it('reads no other key for the service', () => {
    expect(blueprintService({ bda_backend: 'textract-insights' })).toBe('bedrock-data-automation');
  });
});

describe('blueprintServicesFromMetering', () => {
  it('names Amazon Bedrock Data Automation from BDAProject/bda keys', () => {
    expect(
      blueprintServicesFromMetering({
        'BDAProject/bda/documents-custom': { pages: 3 },
        'BDAProject/bda/documents-standard': { pages: 0 },
      }),
    ).toEqual(['bedrock-data-automation']);
  });

  it('names Amazon Textract Insights from TextractInsights/textract-insights keys', () => {
    expect(
      blueprintServicesFromMetering({
        'TextractInsights/textract-insights/documents-custom': { pages: 3 },
        'TextractInsights/textract-insights/documents-extraction': { pages: 1 },
      }),
    ).toEqual(['textract-insights']);
  });

  it('names nothing for a Pipeline-mode document, including one OCRed with the bda backend', () => {
    expect(
      blueprintServicesFromMetering({
        'OCR/bda/documents-standard': { pages: 1 },
        'Classification/bedrock/us.amazon.nova-2-lite-v1:0': { inputTokens: 10 },
      }),
    ).toEqual([]);
    expect(blueprintServicesFromMetering({ 'OCR/textract/analyze_document': { pages: 1 } })).toEqual([]);
  });

  it('does not read a skipped blueprint step as a service having run', () => {
    expect(blueprintServicesFromMetering({ 'BDAProject/bda/documents-skip': { documents: 1 } })).toEqual([]);
    expect(
      blueprintServicesFromMetering({
        'TextractInsights/textract-insights/documents-custom': { pages: 2 },
        'BDAProject/bda/documents-skip': { documents: 1 },
      }),
    ).toEqual(['textract-insights']);
  });

  it('names both, in a fixed order, when the document carries both', () => {
    expect(
      blueprintServicesFromMetering({
        'TextractInsights/textract-insights/documents-custom': { pages: 2 },
        'BDAProject/bda/documents-custom': { pages: 2 },
      }),
    ).toEqual(['bedrock-data-automation', 'textract-insights']);
  });

  it('names nothing without metering', () => {
    expect(blueprintServicesFromMetering(null)).toEqual([]);
    expect(blueprintServicesFromMetering(undefined)).toEqual([]);
    expect(blueprintServicesFromMetering({})).toEqual([]);
  });
});

describe('blueprintServiceName', () => {
  it('gives each service its product name', () => {
    const intl = createIntl({ locale: 'en', messages: {} });
    expect(blueprintServiceName('bedrock-data-automation', intl)).toBe('Amazon Bedrock Data Automation');
    expect(blueprintServiceName('textract-insights', intl)).toBe('Amazon Textract Insights');
  });
});

describe('isBlueprintMeteringKey', () => {
  it('recognises both services and nothing else', () => {
    expect(isBlueprintMeteringKey('BDAProject/bda/documents-custom')).toBe(true);
    expect(isBlueprintMeteringKey('TextractInsights/textract-insights/documents-extraction')).toBe(true);
    expect(isBlueprintMeteringKey('OCR/bda/pages')).toBe(false);
    expect(isBlueprintMeteringKey('OCR/textract-insights/documents-extraction')).toBe(false);
  });
});
