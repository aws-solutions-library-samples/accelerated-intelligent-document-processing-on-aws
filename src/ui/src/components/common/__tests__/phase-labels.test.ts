// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { createIntl } from 'react-intl';
import { describe, expect, it } from 'vitest';

import { phaseLabel, phaseMessages } from '../phase-labels';

const fr = createIntl({
  locale: 'fr-CA',
  defaultLocale: 'en',
  messages: {
    'documents.estimatedCost.phase.ocr': 'Reconnaissance de texte',
    'documents.estimatedCost.phase.bdaProject': 'Projet Bedrock Data Automation',
  },
  onError: () => undefined,
});
const en = createIntl({ locale: 'en', defaultLocale: 'en' });

describe('phaseLabel', () => {
  it('gives the translated label under fr-CA', () => {
    expect(phaseLabel('OCR', fr)).toBe('Reconnaissance de texte');
    expect(phaseLabel('BDAProject', fr)).toBe('Projet Bedrock Data Automation');
  });

  it('shows every phase as metered under en', () => {
    for (const context of Object.keys(phaseMessages)) expect(phaseLabel(context, en)).toBe(context);
  });

  it('shows an unknown context as metered', () => {
    expect(phaseLabel('SomeFuturePhase', fr)).toBe('SomeFuturePhase');
    expect(phaseLabel('constructor', fr)).toBe('constructor');
  });

  it('keeps the ids the catalogs hold: documents.estimatedCost.phase.<context in camel case>', () => {
    const ids = Object.entries(phaseMessages).map(([context, message]) => [context, message.id]);
    expect(ids).toHaveLength(26);
    for (const [context, id] of ids) {
      const camel =
        context === 'OCR' ? 'ocr' : context === 'BDAProject' ? 'bdaProject' : context.charAt(0).toLowerCase() + context.slice(1);
      expect(id).toBe(`documents.estimatedCost.phase.${camel}`);
    }
  });

  it('is the one set: the Estimated Cost table words its phases through it and holds none of its own', () => {
    const source = readFileSync(join(__dirname, '..', '..', 'document-panel', 'MeteringTable.tsx'), 'utf8');
    expect(source).toContain("import { phaseLabel } from '../common/phase-labels';");
    expect(source).not.toContain('documents.estimatedCost.phase.');
  });
});
